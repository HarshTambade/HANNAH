# HANNAH OS developer edition: login shell environment.
# os-release says ID=hannah, which rosdep does not know; HANNAH OS is Ubuntu
# 26.04 underneath, so rosdep resolves packages as Ubuntu resolute.
export ROS_OS_OVERRIDE=ubuntu:26.04:resolute
# ROS 2 is not sourced automatically; run: . /opt/ros/lyrical/setup.sh
# HANNAH's simulators: python3 -m hannah_edge simulate, python3 -m hannah_robot
