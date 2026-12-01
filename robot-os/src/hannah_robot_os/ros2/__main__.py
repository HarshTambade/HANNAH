"""python3 -m hannah_robot_os.ros2 --config /etc/hannah-robot-os/config.json (started by scripts/start-ros2.sh)."""
import sys

from .runtime import main

if __name__ == "__main__":
    sys.exit(main())
