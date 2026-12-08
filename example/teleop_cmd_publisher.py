#!/usr/bin/env python3
"""
测试程序：向 rt/fsm/teleop/cmd 话题以 50 Hz 发布遥操动作帧。

用法:
    # 持续发布默认站姿（静止也持续发送），Ctrl+C 停止
    python3 example/teleop_cmd_publisher.py

    # 指定网卡和 DDS domain（需与 unitree_server 启动时的配置一致）
    python3 example/teleop_cmd_publisher.py --interface eth0 --domain-id 0

    # 发布小幅正弦动作，便于观察关节跟踪效果
    python3 example/teleop_cmd_publisher.py --sine

    # 从文件逐帧发布动作：36 列视为完整 _robot 帧，29 列视为纯关节角
    python3 example/teleop_cmd_publisher.py --motion-file dance.npy

说明:
    - 话题: rt/fsm/teleop/cmd (std_msgs/String)
    - 每条消息为 JSON: {"name", "frame_id", "frame"}
    - name 后缀为 _robot，frame 为 36 维（根位置3 + 根四元数4 + 关节角29）
"""

from __future__ import annotations

import argparse
import json
import math
import time

import numpy as np

from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelPublisher
from unitree_sdk2py.idl.std_msgs.msg.dds_ import String_

TOPIC_TELEOP_CMD = "rt/fsm/teleop/cmd"
TELEOP_FPS = 50.0

# 默认站姿：与文档 DEFAULT_FRAME 一致。
DEFAULT_FRAME = [
    0, 0, 0.77,
    0, 0, 0, 1,
    -0.15, 0, 0, 0.3, -0.15, 0,
    -0.15, 0, 0, 0.3, -0.15, 0,
    0, 0, 0,
    0.26, 0.14, -0.09, 0.96, 0, 0, 0,
    0.26, -0.14, 0.09, 0.96, 0, 0, 0,
]


def build_robot_frame(joints) -> list:
    """由 29 维关节角构造 36 维 _robot 帧。"""
    joints = list(joints)
    if len(joints) != 29:
        raise ValueError(f"expected 29 joints, got {len(joints)}")
    return [0.0, 0.0, 0.77, 0.0, 0.0, 0.0, 1.0] + joints


def load_frames(motion_file: str) -> list:
    """读取动作文件，返回 36 维 _robot 帧列表。

    支持 .npy（2D 数组）与 .npz（优先取 joint_pos / frames 键）。
    列数为 36 时视为完整帧，为 29 时视为纯关节角（自动补齐根位姿）。
    """
    data = np.load(motion_file, allow_pickle=False)

    if hasattr(data, "files"):  # npz
        keys = list(data.files)
        if "joint_pos" in keys:
            arr = data["joint_pos"]
        elif "frames" in keys:
            arr = data["frames"]
        elif keys:
            arr = data[keys[0]]
        else:
            raise ValueError("empty npz file")
    else:
        arr = data

    arr = np.asarray(arr, dtype=np.float64)
    if arr.ndim != 2:
        raise ValueError(f"motion file must be 2D, got shape {arr.shape}")

    n_cols = arr.shape[1]
    if n_cols == 36:
        frames = [list(row) for row in arr]
    elif n_cols == 29:
        frames = [build_robot_frame(row) for row in arr]
    else:
        raise ValueError(
            f"motion file must have 36 (_robot) or 29 (joints) columns, got {n_cols}"
        )
    return frames


def build_frame(args, frame_id: int, frames, t0: float) -> list:
    """构造当前要发送的一帧。"""
    if frames is not None:
        return list(frames[frame_id % len(frames)])

    if args.sine:
        t = time.perf_counter() - t0
        joints = list(DEFAULT_FRAME[7:])
        # 小幅摆动腰 roll 与左右肘，便于观察跟踪效果。
        joints[13] = 0.15 * math.sin(2 * math.pi * 0.3 * t)   # waist_roll
        joints[18] = 0.2 * math.sin(2 * math.pi * 0.3 * t)    # left_elbow
        joints[25] = -0.2 * math.sin(2 * math.pi * 0.3 * t)   # right_elbow
        return build_robot_frame(joints)

    return list(DEFAULT_FRAME)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="向 rt/fsm/teleop/cmd 发布 _robot 遥操动作帧",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--interface", default="lo", help="DDS 网卡名")
    parser.add_argument("--domain-id", type=int, default=1, help="DDS domain id")
    parser.add_argument("--motion-file", default=None, help="动作文件路径（.npy / .npz）")
    parser.add_argument("--sine", action="store_true", help="发布小幅正弦动作")
    parser.add_argument("--hz", type=float, default=TELEOP_FPS, help="发送频率，须为 50 Hz")
    args = parser.parse_args()

    if abs(args.hz - TELEOP_FPS) > 1e-6:
        print(f"[WARN] 文档要求 50 Hz，当前为 {args.hz} Hz")

    ChannelFactoryInitialize(args.domain_id, args.interface)

    publisher = ChannelPublisher(TOPIC_TELEOP_CMD, String_)
    publisher.Init()
    message = String_(data="")

    # 每次运行使用唯一名称，但必须保留 _robot 后缀。
    name = f"demo_{time.time_ns()}_robot"

    frames = load_frames(args.motion_file) if args.motion_file else None
    if frames is not None:
        print(f"[INFO] loaded {len(frames)} frames from {args.motion_file}")

    frame_id = 0
    interval = 1.0 / args.hz
    next_time = time.perf_counter()
    t0 = time.perf_counter()

    print(
        f"[INFO] publishing to {TOPIC_TELEOP_CMD} "
        f"(name={name}, domain={args.domain_id}, interface={args.interface}, {args.hz} Hz)"
    )
    print("[INFO] press Ctrl+C to stop")

    try:
        while True:
            frame = build_frame(args, frame_id, frames, t0)

            message.data = json.dumps(
                {"name": name, "frame_id": frame_id, "frame": frame}
            )
            publisher.Write(message)
            frame_id += 1

            next_time += interval
            sleep_time = next_time - time.perf_counter()
            if sleep_time > 0:
                time.sleep(sleep_time)
            else:
                print("[WARN] send timed out, below target Hz")
                next_time = time.perf_counter()
    except KeyboardInterrupt:
        print("\n[INFO] stopped")


if __name__ == "__main__":
    main()
