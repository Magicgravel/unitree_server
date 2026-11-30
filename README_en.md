# unitree_server

Unitree robot server: provides RPC services externally, forwarding high-level interface calls from `unitree_sdk2` to `unitree_mujoco`.

```
unitree_sdk (provides high-level interfaces, called by clients) <---> unitree_server (simulates PC1 server, handles interface calls) <---> unitree_mujoco (robot simulation) or unitree_robot (real robot)
```

Supported: Unitree G1, Go2

Planned: Unitree R1

## Features

| G1 Services | Module | Description |
|------|------|------|
| Locomotion control (`--loco`) | `G1LocoServer` | Full-body locomotion control based on FSM + locomotion policy (ONNX), [policy source](robot/g1/loco/policy/README.md) |
| Audio playback (`--audio`) | `G1AudioServer` | Receives PCM audio streams and plays them (volume control / stop playback) |
| (In development) Arm actions (`--arm`) | `G1ArmActionServer` | Execute built-in / custom arm actions, get action list |

| Go2 Services | Module | Description |
|------|------|------|
| (In development) Locomotion control (`--sport`) | `Go2SportServer` | Full-body locomotion control based on FSM + locomotion policy (ONNX), [policy source](robot/go2/loco/policy/README.md) |

## Directory Structure

```
unitree_server/
├── unitree_server.py   # Service entry point
├── robot/
│   ├── common          # Common components
│   ├── g1/
│   │   ├── wireless_controller/    # Gamepad control
│   │   │   └── wireless_controller_server.py
│   │   ├── loco/                   # Locomotion control service
│   │   │   ├── g1_loco_server.py       #   RPC server
│   │   │   ├── motion.py               #   Motion controller (MotionController / MoveController)
│   │   │   ├── config.yaml             #   Locomotion control configuration
│   │   │   ├── fsm/                    #   Finite state machine
│   │   │   ├── states/                 #   FSM states (zero torque / passive / fixed posture / walking)
│   │   │   ├── common/                 #   Simulation / real-robot low-level communication, data structures
│   │   │   └── policy/                 #   Locomotion policy (ONNX + deploy config)
│   │   ├── audio/                  # Audio service
│   │   └── arm/                    # Arm action service (in development)
│   ├── go2/
│   │   └── sport/                  # Locomotion control service (in development)
│   ├── ...
├── example/                    # Client example scripts
└── unitree_mujoco/             # Simulation submodule (git submodule)
```

## Installation

```bash
# 1. Clone the repository and pull the simulation submodule
git clone https://github.com/Magicgravel/unitree_server.git
cd unitree_server
git submodule update --init --recursive

# 2. Set up a virtual environment
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# 3. Install unitree_sdk2py
git clone https://github.com/unitreerobotics/unitree_sdk2_python.git
pip install -e unitree_sdk2_python
# If you encounter an installation error, see:
# https://support.unitree.com/home/zh/developer/Python#heading-5

# 4. Fix a code bug in unitree_sdk2_python, at line 22
sed -i 's/^\(\s*\)self\.__apiBinarySet = {}\s*$/\1self.__apiBinarySet = set()/' unitree_sdk2py/rpc/server.py
```

## Quick Start

### 1. Start the service

```bash
# Simulation mode, start locomotion control + audio + arm actions at the same time
python3 unitree_server.py --sim --loco --audio --arm

# Real-robot mode, locomotion control only (change the network interface as needed)
# Must enter debug mode first
python3 unitree_server.py --loco --interface eth0 --domain_id 0
```

### 2. Command-line arguments

| Argument | Default | Description |
|------|--------|------|
| `--domain_id` | `0` | DDS domain ID |
| `--interface` | `lo` | Name of the network interface connected to the robot |
| `--sim` | OFF | Run unitree_mujoco simulation |
| `--robot` | `g1` | Robot model |
| `--joystick` | OFF | Start using a gamepad to emulate R3 |
| `--loco` | OFF | Start the locomotion control service |
| `--audio` | OFF | Start the audio playback service |
| `--arm` | OFF | Start the arm action service |

### 3. Gamepad control

The gamepad service subscribes to the `rt/lowstate` topic to parse button combinations and maps the combinations to the corresponding service actions:

Button combinations are expressed using DSL expressions, for example:

| Combination | Action |
| ---- | ---- |
| `LT + Y` | Zero torque (`kInvalid`) |
| `LT(2s) + B` | Passive mode (`kPassive`) |
| `LT + up` | Fixed stand (`kFixStand`) |
| `start.on_pressed` | 29-DOF walk/run (`kCpyWalkRun29dofs`) |
| `up.on_pressed` / `down.on_pressed` | Volume +10 / -10 |
| `X.on_pressed` | Execute arm action `shake hand` |

### 4. Client examples

Clients use unitree_sdk2 to connect to unitree_server via `network_interface=lo, domain_id=1`

```bash
# Comprehensive tests of G1's LocoClient, AudioClient, G1ArmActionClient interfaces
example/g1_sdk_test.ipynb

# Keyboard control of the robot (Go2/G1, etc., switch SportClient according to the comments in the script)
python3 example/ctrl_keyboard.py lo

# Play WAV audio (requires 16 kHz mono PCM)
python3 example/t_g1_play_wav.py lo example/test.wav
```

## Server Interfaces

- **G1**
  - **Locomotion control** (`service: "loco"`)
    - `GetFsmId`: Get the FSM state
    - `SetFsmId`: Switch the FSM state
      - Zero torque: 0
      - Damping: 1
      - Locked stand: 4
      - Locomotion control mode: 500, 501, 801, 802
    - `SetVelocity`: Set forward / lateral / yaw velocity
    - `SetArmTask`: Set arm task (in development)
    - `SwitchToUserCtrl`: Switch to user control mode
    - `SwitchToInternalCtrl`: Switch to internal locomotion control
  - **Audio** (`service: "audio"`)
    - `PlayStream`: Stream PCM data for playback
    - `PlayStop` / `GetVolume` / `SetVolume`
  - **Arm actions** (`in development` `service: "arm action"`)
    - `ExecuteAction` / `GetActionList` / `ExecuteCustomAction` / `StopCustomAction`
- **Go2**
  - **Locomotion control** (`service: "sport"`)
    - In development...

For specific API IDs, see `unitree_sdk2py/{robot}/{loco,audio,arm}/*_api.py`.

## Notes

- `G1LocoServer` will wait for `rt/lowstate` data to arrive before continuing, so make sure the unitree_mujoco simulation is open or the network interface is connected to the robot.
- Audio playback uses the system `aplay` to play 16 kHz mono S16_LE PCM, which requires `alsa-utils` to be installed.
- Simulation mode will open a MuJoCo viewer window; exiting the viewer or pressing `Ctrl+C` will stop the service.
