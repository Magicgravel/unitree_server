"""Teleop mode: track a live reference stream with the SuperMimic policy (ONNX).

The reference trajectory arrives over the DDS topic ``rt/fsm/teleop/cmd`` as
JSON messages (``std_msgs/String``), using the ``_robot`` 36-dim layout:

  * ``name``     : stream name, must end with ``_robot``
  * ``frame_id`` : frame counter
  * ``frame``    : [root_pos(3), root_quat xyzw(4), joint_pos(29)]

Each incoming frame is converted into the same 68-d goal feature used at training
time (``joint_pos - q0, joint_vel, gravity_b, ang_vel_b, lin_vel_heading,
height``); the last ``future_frames`` frames form the 680-d goal. The ONNX
SuperMimic policy consumes ``obs_hist`` (robot proprioception history) + ``goal``
(reference window) and outputs a normalized joint offset, exactly like the
original offline replay.

If the stream stops for ``COMMAND_TIMEOUT`` seconds, the reference window is
refilled with the default standing pose so the policy drives the robot back to
the default action (per the teleop document).
"""

import json
import os
import queue
import time
from collections import deque

import numpy as np
import onnxruntime as ort
import yaml

from unitree_sdk2py.core.channel import ChannelSubscriber
from unitree_sdk2py.idl.std_msgs.msg.dds_ import String_

from ....common.fsm.fsm_state import FSMState
from ....common.ctrlcomp import StateAndCmd, PolicyOutput

current_dir = os.path.dirname(os.path.abspath(__file__))
policy_path = os.path.join(current_dir, "../policy")

TELEOP_CMD_TOPIC = "rt/fsm/teleop/cmd"
DEPLOY_FILE = os.path.join(policy_path, "mimic/params/deploy.yaml")
ONNX_FILE = os.path.join(policy_path, "mimic/exported/supermimic_policy.onnx")

# 控制频率 50 Hz；超过该时长未收到新参考帧则恢复默认站姿。
COMMAND_TIMEOUT = 0.5

GRAVITY_W = np.array([0.0, 0.0, -1.0], dtype=np.float32)

# 默认站姿参考帧（与文档 DEFAULT_FRAME 一致，36 维 _robot 布局）。
DEFAULT_RAW = np.array(
    [
        0.0, 0.0, 0.77,
        0.0, 0.0, 0.0, 1.0,          # root_quat xyzw
        -0.15, 0.0, 0.0, 0.3, -0.15, 0.0,
        -0.15, 0.0, 0.0, 0.3, -0.15, 0.0,
        0.0, 0.0, 0.0,
        0.26, 0.14, -0.09, 0.96, 0.0, 0.0, 0.0,
        0.26, -0.14, 0.09, 0.96, 0.0, 0.0, 0.0,
    ],
    dtype=np.float64,
)


def _quat_apply_inverse(q: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Rotate v by the inverse of quaternion q (wxyz). Matches mjlab quat_apply_inverse."""
    q = np.asarray(q, dtype=np.float32)
    v = np.asarray(v, dtype=np.float32)
    xyz = q[..., 1:]
    w = q[..., 0:1]
    t = 2.0 * np.cross(xyz, v)
    return v - w * t + np.cross(xyz, t)


def _yaw_quat(q: np.ndarray) -> np.ndarray:
    """Keep only the yaw component of quaternion q (wxyz). Matches mjlab yaw_quat."""
    q = np.asarray(q, dtype=np.float32)
    w, x, y, z = q[..., 0], q[..., 1], q[..., 2], q[..., 3]
    yaw = np.arctan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))
    out = np.zeros_like(q)
    out[..., 0] = np.cos(yaw / 2.0)
    out[..., 3] = np.sin(yaw / 2.0)
    return out


def _quat_to_ang_vel(prev_q: np.ndarray, cur_q: np.ndarray, dt: float) -> np.ndarray:
    """Approximate world-frame angular velocity from two consecutive wxyz quaternions."""
    prev_q = np.asarray(prev_q, dtype=np.float32)
    cur_q = np.asarray(cur_q, dtype=np.float32)
    pw, px, py, pz = prev_q[0], prev_q[1], prev_q[2], prev_q[3]
    qw, qx, qy, qz = cur_q[0], cur_q[1], cur_q[2], cur_q[3]

    # delta = cur_q * conj(prev_q)
    dw = qw * pw + qx * px + qy * py + qz * pz
    dx = -qw * px + qx * pw + qy * pz - qz * py
    dy = -qw * py - qx * pz + qy * pw + qz * px
    dz = -qw * pz + qx * py - qy * px + qz * pw

    norm = np.sqrt(dw * dw + dx * dx + dy * dy + dz * dz)
    if norm > 1e-12:
        dw /= norm
        dx /= norm
        dy /= norm
        dz /= norm
    if dw < 0.0:
        dx, dy, dz = -dx, -dy, -dz

    return (2.0 * np.array([dx, dy, dz], dtype=np.float32)) / max(float(dt), 1e-4)


class TeleopMode(FSMState):
    name = "teleop_mode"

    def __init__(self, kwargs):
        super().__init__()
        self.name = TeleopMode.name

        self.state_cmd: StateAndCmd = kwargs.get("state_cmd")
        self.policy_output: PolicyOutput = kwargs.get("policy_output")
        self.num_joints: int = self.state_cmd.num_joints

        deploy_file = kwargs.get("deploy_file", DEPLOY_FILE)
        onnx_file = kwargs.get("onnx_file", ONNX_FILE)

        with open(deploy_file, "r") as f:
            cfg = yaml.safe_load(f)

        self.default_angles = np.array(cfg["default_joint_pos"], dtype=np.float32)
        self.action_scale = np.array(cfg["action_scale"], dtype=np.float32)
        self.kps = np.array(cfg["stiffness"], dtype=np.float32)
        self.kds = np.array(cfg["damping"], dtype=np.float32)
        self.history = int(cfg["history"])
        self.future_frames = int(cfg["future_frames"])
        self.control_dt = float(cfg.get("control_dt", 0.02))
        self.goal_dim = int(cfg["goal_dim"])
        self.goal_per_frame = self.goal_dim // self.future_frames

        # ONNX inference session.
        self.sess = ort.InferenceSession(onnx_file)
        self.input_names = [i.name for i in self.sess.get_inputs()]
        self.output_name = self.sess.get_outputs()[0].name

        # Reference stream: the DDS handler pushes raw 36-d frames, run() drains
        # them and maintains the 68-d goal feature window.
        self.ref_queue = queue.Queue(maxsize=512)
        self.ref_feat = deque(maxlen=self.future_frames)
        self._prev_raw = None
        self._prev_time = None
        self._last_ref_time = 0.0
        self._in_default_hold = True
        self._warned = set()

        # Proprioception history buffers (term-major, oldest -> newest).
        self.hist_q = deque(maxlen=self.history)
        self.hist_dq = deque(maxlen=self.history)
        self.hist_ang = deque(maxlen=self.history)
        self.hist_grav = deque(maxlen=self.history)
        self.hist_act = deque(maxlen=self.history)

        self.qj = np.zeros(self.num_joints, dtype=np.float32)
        self.dqj = np.zeros(self.num_joints, dtype=np.float32)
        self.ang_vel = np.zeros(3, dtype=np.float32)
        self.gravity_orientation = np.zeros(3, dtype=np.float32)
        self.last_action = np.zeros(self.num_joints, dtype=np.float32)

        self._initialized = False

        self.teleop_cmd_suber = ChannelSubscriber(TELEOP_CMD_TOPIC, String_)
        self.teleop_cmd_suber.Init(self._teleop_cmd_handler, 10)

        print(f"Teleop mode initialized (topic: {TELEOP_CMD_TOPIC})")

    # ---------------------------------------------------------------- setup

    def _frame_features(self, prev_raw, prev_time, cur_raw, cur_time) -> np.ndarray:
        """Convert one 36-d _robot frame into a 68-d goal feature vector."""
        cur_raw = np.asarray(cur_raw, dtype=np.float64)
        joint_pos = cur_raw[7:36].astype(np.float32)

        # 文档中根四元数为 xyzw，策略内部使用 wxyz。
        qx, qy, qz, qw = cur_raw[3], cur_raw[4], cur_raw[5], cur_raw[6]
        root_quat = np.array([qw, qx, qy, qz], dtype=np.float32)

        if prev_raw is not None and prev_time is not None:
            prev_raw = np.asarray(prev_raw, dtype=np.float64)
            dt = max(float(cur_time - prev_time), 1e-4)
            joint_vel = ((joint_pos - prev_raw[7:36].astype(np.float32)) / dt).astype(np.float32)
            root_lin_vel = ((cur_raw[0:3] - prev_raw[0:3]) / dt).astype(np.float32)
            pqx, pqy, pqz, pqw = prev_raw[3], prev_raw[4], prev_raw[5], prev_raw[6]
            prev_quat = np.array([pqw, pqx, pqy, pqz], dtype=np.float32)
            ang_vel_w = _quat_to_ang_vel(prev_quat, root_quat, dt)
        else:
            joint_vel = np.zeros(self.num_joints, dtype=np.float32)
            root_lin_vel = np.zeros(3, dtype=np.float32)
            ang_vel_w = np.zeros(3, dtype=np.float32)

        gravity_b = _quat_apply_inverse(root_quat, GRAVITY_W)
        ang_vel_b = _quat_apply_inverse(root_quat, ang_vel_w)
        lin_vel_heading = _quat_apply_inverse(_yaw_quat(root_quat), root_lin_vel)
        height = cur_raw[2:3].astype(np.float32)

        return np.concatenate(
            [
                joint_pos - self.default_angles,
                joint_vel,
                gravity_b,
                ang_vel_b,
                lin_vel_heading,
                height,
            ]
        ).astype(np.float32)

    def _teleop_cmd_handler(self, msg: String_) -> None:
        data = msg.data
        if not data:
            return
        try:
            payload = json.loads(data)
        except (json.JSONDecodeError, TypeError):
            return
        if not isinstance(payload, dict):
            return

        name = payload.get("name")
        frame = payload.get("frame")
        if not isinstance(name, str) or not isinstance(frame, list):
            return

        if not name.endswith("_robot"):
            if name.endswith("_smpl"):
                self._warn_once(
                    "smpl-unsupported",
                    f"[TeleopMode] '{name}' uses the _smpl layout, which is not supported here",
                )
            else:
                self._warn_once(
                    "unknown-name",
                    f"[TeleopMode] '{name}' must end with '_robot' or '_smpl'",
                )
            return

        if len(frame) != 36:
            self._warn_once(
                "bad-frame-len",
                f"[TeleopMode] '{name}' _robot frame must have 36 elements, got {len(frame)}",
            )
            return

        arr = np.asarray(frame, dtype=np.float64)
        if not np.all(np.isfinite(arr)):
            self._warn_once(
                "non-finite",
                f"[TeleopMode] '{name}' frame contains NaN or Infinity",
            )
            return

        try:
            self.ref_queue.put_nowait((arr, time.monotonic()))
        except queue.Full:
            self._warn_once(
                "queue-full",
                "[TeleopMode] reference queue full, dropping frame",
            )

    # ------------------------------------------------------------- FSM hooks

    def enter(self):
        self._initialized = False
        self.last_action[:] = 0.0
        self.hist_q.clear()
        self.hist_dq.clear()
        self.hist_ang.clear()
        self.hist_grav.clear()
        self.hist_act.clear()

        # 丢弃进入状态前缓存的旧参考帧。
        while not self.ref_queue.empty():
            try:
                self.ref_queue.get_nowait()
            except queue.Empty:
                break

        self._prev_raw = None
        self._prev_time = None
        self._last_ref_time = 0.0
        self._set_default_reference()
        print("[TeleopMode] entered; waiting for teleop commands...")

    def run(self):
        self._read_state()

        # 处理新到达的参考帧。
        newest_time = None
        while True:
            try:
                raw, recv_time = self.ref_queue.get_nowait()
            except queue.Empty:
                break
            feat = self._frame_features(self._prev_raw, self._prev_time, raw, recv_time)
            self.ref_feat.append(feat)
            self._prev_raw = raw
            self._prev_time = recv_time
            newest_time = recv_time
            self._in_default_hold = False
        if newest_time is not None:
            self._last_ref_time = newest_time

        # 停止发送后恢复默认站姿参考。
        if (
            not self._in_default_hold
            and (time.monotonic() - self._last_ref_time) > COMMAND_TIMEOUT
        ):
            print("[TeleopMode] teleop stream stopped, reverting to default pose")
            self._set_default_reference()

        # 观测历史（与训练时 reset 逻辑一致：首次观测回填整段历史）。
        q_rel = self.qj - self.default_angles
        if not self._initialized:
            for _ in range(self.history):
                self._append(q_rel)
            self._initialized = True
        else:
            self._append(q_rel)

        obs = self._build_obs()
        goal = self._build_goal()

        feeds = {}
        for name in self.input_names:
            if name == "obs_hist":
                feeds[name] = obs.reshape(1, -1)
            elif name == "goal":
                feeds[name] = goal.reshape(1, -1)
            else:
                raise ValueError(f"Unexpected ONNX input: {name}")

        action = self.sess.run([self.output_name], feeds)[0].reshape(-1).astype(np.float32)
        self.last_action = action.copy()

        target_q = action * self.action_scale + self.default_angles
        self.policy_output.actions = target_q.copy()
        self.policy_output.kps = self.kps.copy()
        self.policy_output.kds = self.kds.copy()

    def exit(self):
        pass

    # --------------------------------------------------------------- helpers

    def _set_default_reference(self) -> None:
        feat = self._frame_features(None, None, DEFAULT_RAW, 0.0)
        self.ref_feat.clear()
        for _ in range(self.future_frames):
            self.ref_feat.append(feat.copy())
        self._prev_raw = None
        self._prev_time = None
        self._in_default_hold = True

    def _read_state(self) -> None:
        self.qj = np.array(
            [m.q for m in self.state_cmd.lowstate.motor_state[: self.num_joints]], dtype=np.float32
        )
        self.dqj = np.array(
            [m.dq for m in self.state_cmd.lowstate.motor_state[: self.num_joints]], dtype=np.float32
        )

        imu = self.state_cmd.lowstate.imu_state
        self.ang_vel = np.array(
            [imu.gyroscope[0], imu.gyroscope[1], imu.gyroscope[2]], dtype=np.float32
        )
        w, x, y, z = imu.quaternion[0], imu.quaternion[1], imu.quaternion[2], imu.quaternion[3]
        self.gravity_orientation = np.array(
            [
                -2.0 * (x * z - w * y),
                -2.0 * (y * z + w * x),
                2.0 * (x * x + y * y) - 1.0,
            ],
            dtype=np.float32,
        )

    def _append(self, q_rel: np.ndarray) -> None:
        self.hist_q.append(q_rel.copy())
        self.hist_dq.append(self.dqj.copy())
        self.hist_ang.append(self.ang_vel.copy())
        self.hist_grav.append(self.gravity_orientation.copy())
        self.hist_act.append(self.last_action.copy())

    def _build_obs(self) -> np.ndarray:
        # Term-major, oldest -> newest:
        # [joint_pos_rel | joint_vel | base_ang_vel | projected_gravity | last_action]
        return np.concatenate(
            [
                np.concatenate(list(self.hist_q)),
                np.concatenate(list(self.hist_dq)),
                np.concatenate(list(self.hist_ang)),
                np.concatenate(list(self.hist_grav)),
                np.concatenate(list(self.hist_act)),
            ]
        ).astype(np.float32)

    def _build_goal(self) -> np.ndarray:
        feats = list(self.ref_feat)
        if not feats:
            feats = [np.zeros(self.goal_per_frame, dtype=np.float32)]
        while len(feats) < self.future_frames:
            feats.append(feats[-1].copy())
        goal = np.concatenate(feats[: self.future_frames])
        return goal.reshape(1, -1).astype(np.float32)

    def _warn_once(self, key: str, message: str) -> None:
        if key in self._warned:
            return
        self._warned.add(key)
        print(message)