import os
import sys
UNITREE_MUJOCO_DIR = os.path.dirname(os.path.abspath(__file__)) + "/unitree_mujoco"
if not os.path.exists(UNITREE_MUJOCO_DIR):
    print(f"[unitree_mujoco_launcher] simulation directory not found: {UNITREE_MUJOCO_DIR}")
    print(f"[unitree_mujoco_launcher] clone the repository using:")
    print(f"    git clone https://github.com/Magicgravel/unitree_mujoco.git")
    print(f"    or")
    print(f"    git submodule update --init --recursive")
    sys.exit(1)

# Ensure modules inside unitree_mujoco/ are importable when launching from repository root.
if UNITREE_MUJOCO_DIR not in sys.path:
    sys.path.insert(0, UNITREE_MUJOCO_DIR)
py_path_entries = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
if UNITREE_MUJOCO_DIR not in py_path_entries:
    os.environ["PYTHONPATH"] = os.pathsep.join([UNITREE_MUJOCO_DIR, *py_path_entries])

import yaml
from unitree_mujoco import UnitreeMujoco


class UnitreeMujocoLauncher:
    def __init__(self, config):
        self.config = config
        
        with open("unitree_mujoco/config.yaml", "r") as f:
            unitree_mujoco_config = yaml.safe_load(f)
        for key, value in config.items():
            if key in unitree_mujoco_config:
                unitree_mujoco_config[key] = value
        
        self.unitree_mujoco = UnitreeMujoco(unitree_mujoco_config)
    
    def start_simulation(self):
        self.unitree_mujoco.start_simulation()

    def stop_simulation(self):
        self.unitree_mujoco.stop_simulation()
    
    def reset(self):
        self.unitree_mujoco.reset()