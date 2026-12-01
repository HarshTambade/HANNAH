# ROS2 Integration

Nothing here has run with ROS 2 or on a robot (no ROS 2 or colcon on the development machine).

## Contents

- `ros2_control.diffdrive.yaml` - ros2_control controller manager template for differential drive (template, unvalidated).
- `hannah_robot_os_hardware` - `ament_python` skeleton for a ros2_control hardware interface (not built into the image).
- `Dockerfile.ros2-ci` - colcon build check of the skeleton on `ros:lyrical-ros-base`.

## ROS 2 runtime

`hannah-ros2-runtime.service` runs `scripts/start-ros2.sh`, which sources
`/opt/ros/lyrical/setup.bash` and runs `python3 -m hannah_robot_os.ros2`
(`src/hannah_robot_os/ros2/`). The node:

- takes `/cmd_vel` (geometry_msgs/Twist) only when the config has
  `"ros2": {"cmd_vel": true}`. Each message is checked by the safety gateway,
  which follows the safety-gateway service's shared state (a missing or stale
  state refuses motion). Non-finite or stale messages are dropped; a refused
  command never reaches the motors. Allowed commands are handed to the
  motor-controller service (`motors/inbox.py`), which checks them again with
  its own gateway and motor manager;
- stops the motors when no valid `/cmd_vel` arrives within
  `ros2.cmd_vel_timeout_ms` (default and maximum: the safety watchdog timeout);
- latches a stop on `/hannah/estop` (std_msgs/Bool, true) and asks the safety
  gateway to engage. `false` releases nothing: use `hannah-robot-os safety
  release` and `safety reset --operator NAME`;
- publishes `/hannah/safety_state` (std_msgs/String, JSON), and
  `/hannah/wheel_status` (JSON) only with wheel readings the motor controllers
  reported. No odometry pose is computed.

`python3 -m hannah_robot_os.ros2 --config FILE --check` builds everything but
the ROS node and prints the settings, without ROS installed.

## Safety boundary

ROS2/Nav2 receives validated high-level goals/commands. It does not bypass the HANNAH safety gateway or motor controller limits. Hardware emergency stop and controller watchdogs remain independent.
