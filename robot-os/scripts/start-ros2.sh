#!/usr/bin/env bash
# Start the HANNAH Robot OS ROS 2 runtime (hannah-ros2-runtime.service):
#   start-ros2.sh /etc/hannah-robot-os/config.json
# Sources ROS 2 Lyrical, then runs the bridge (hannah_robot_os/ros2), which
# passes /cmd_vel through the safety gateway. Not run with ROS 2 yet.
set -eu

ros_setup="${HANNAH_ROS_SETUP:-/opt/ros/lyrical/setup.bash}"

if [ "$#" -ne 1 ] || [ -z "$1" ]; then
    echo "usage: start-ros2.sh /etc/hannah-robot-os/config.json" >&2
    exit 2
fi
config="$1"
if [ ! -f "$config" ] || [ ! -r "$config" ]; then
    echo "start-ros2: the config file $config doesn't exist or can't be read; not starting" >&2
    exit 2
fi
if [ ! -f "$ros_setup" ]; then
    echo "start-ros2: ROS 2 Lyrical isn't installed ($ros_setup is missing); not starting" >&2
    exit 1
fi

# ROS's setup scripts read variables that may be unset.
set +u
# shellcheck source=/dev/null
. "$ros_setup"
set -u

exec python3 -m hannah_robot_os.ros2 --config "$config"
