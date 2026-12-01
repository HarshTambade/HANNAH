# ADR 0011: ROS 2 Lyrical Luth as Robot OS middleware

- Status: Accepted (2026-12-01)
- Builds on: ADR 0001 (Ubuntu 26.04), ADR 0005 (Robot OS on Ubuntu 26.04)

## Context

HANNAH Robot OS (the robot edition) needs navigation, a standard hardware
interface and a way to reuse the ROS ecosystem's drivers, without HANNAH
writing its own robotics middleware. ROS 2 Lyrical Luth (May 2026, long-term
support to 2031) is Tier 1 on Ubuntu 26.04 for amd64 and arm64, which matches
the base and its support lifetime (ADR 0001). Jazzy Jalisco is Tier 1 on 24.04
only; on Debian 13 Lyrical is Tier 3, source only (ADR 0005).

HANNAH's robot code was first written against Jazzy, and parts still are:
`robotics/ros2_ws/VERSIONS.yaml` (Jazzy + Gazebo Harmonic for simulation, with
Lyrical + Gazebo Jetty "evaluated and not chosen" on 2026-11-21),
`robotics/runtime/hannah_robot/hal/ros2.py` and `ros2_watchdog.py`,
`robot-os/ros2/README.md`, `robot-os/ros2/Dockerfile.ros2-ci` (`FROM ros:jazzy-ros-base`)
and the ros2_control template. (The CI container moved to `ros:lyrical-ros-base`,
an official image tag, on 2026-12-01.)

## Decision

- **Lyrical on the OS images.** The robot edition installs
  `ros-lyrical-ros-base`, `ros-lyrical-navigation2` and
  `ros-lyrical-nav2-bringup` (`images/mkosi/editions/robot/mkosi.conf`); the
  developer edition installs `ros-lyrical-desktop` and `ros-dev-tools`
  (`editions/developer/mkosi.conf`). No GUI tools on a robot.
- **Packaging.** Binary packages from packages.ros.org, added to the build
  sandbox only. `build.sh` downloads the archive key at build time and refuses
  it unless its fingerprint is `ROS_KEY_FINGERPRINT`
  (`images/mkosi/VERSIONS`); the key is never committed. ROS lands in
  `/opt/ros/lyrical` on the read-only root and is updated with the image, not
  with apt on the robot (ADR 0008). HANNAH's own robot code is not a ROS
  package on the image: `robot-os/src` goes to `/opt/hannah-robot-os` and
  `robotics/runtime` to `/opt/hannah-robot` (`images/tools/assemble.py`).
- **How Robot OS uses ROS.**
  - `hannah-robot.service` starts the robot runtime through
    `start-robot-runtime`, which sources `/opt/ros/lyrical/setup.sh` when it
    exists so the runtime's ROS 2 adapter can use rclpy.
  - That adapter (`hal/ros2.py`) uses standard interfaces only: Odometry, tf2,
    LaserScan, BatteryState, Nav2's `NavigateToPose` action and `SpeedLimit`.
    It never publishes a non-zero velocity, sets a controller parameter,
    enables motors or clears an emergency stop.
  - `hal/ros2_watchdog.py`, a separate process, cancels Nav2 goals and
    publishes zero velocity when the runtime's `/hannah/heartbeat` stops.
  - `hannah-ros2-runtime.service` (from `robot-os/systemd`) runs with
    `ROS_DOMAIN_ID=0` and is skipped unless `/opt/ros/lyrical/setup.bash` and
    `/opt/hannah-robot-os/scripts/start-ros2.sh` exist. The script
    (`robot-os/scripts/start-ros2.sh`, on the image since 2026-12-01) runs
    `hannah_robot_os.ros2`: `/cmd_vel` through the safety gateway to the
    motor-controller service, a `/cmd_vel` watchdog and a latching
    `/hannah/estop`. It takes `/cmd_vel` only when the config's
    `ros2.cmd_vel` is true, and has not run with ROS 2.
  - `robot-os/ros2/hannah_robot_os_hardware` is an `ament_python` skeleton
    for a ros2_control hardware interface; its logic (`interface.py`) has no
    rclpy import and forwards only velocity and stop commands. It is not built
    into the image, and ros2_control is not in the robot edition's package list.
- **DDS.** The default RMW, Fast DDS (`RMW_IMPLEMENTATION=rmw_fastrtps_cpp`
  in `hannah-ros2-runtime.service`). DDS traffic stays on the robot or on a
  network only the robot's computers share; it is never exposed to the
  internet. HANNAH's own link is not DDS: it is outbound HTTPS from the robot
  (`robotics/runtime/hannah_robot/link.py`).
- **SROS 2** for any robot whose ROS graph spans more than one computer. The
  server generates a per-robot keystore in `ros2 security` layout, with
  ECDSA P-256 keys, sros2's default governance (unauthenticated participants
  refused, discovery and data encrypted) and, unlike sros2's default, per-enclave
  permissions limited to the topics, services and actions each node uses
  (`server/trust/sros2.js`). The intended environment is
  `ROS_SECURITY_ENABLE=true`, `ROS_SECURITY_STRATEGY=Enforce`,
  `ROS_SECURITY_KEYSTORE=/etc/hannah/sros2_keystore`. The image does not set
  these yet.
- **Real-time motor control stays outside ROS 2 and outside any model.**
  Closed-loop control runs in the motor controllers' own firmware (ODrive,
  VESC, Dynamixel) or a microcontroller. Robot OS's motor-controller service
  (`robot-os/src/hannah_robot_os/motors`) is a supervisor, not a control loop:
  it clamps speeds, limits acceleration, stops on a 500 ms watchdog
  (`config/default-config.json`) and follows the safety gateway's state. A
  language model plans missions and never sits in a control or safety loop.
  The real-time kernel (`--rt`) is optional and for ROS 2 controllers that
  need it, not a substitute for the controller's own loop.
- **Move the remaining Jazzy files to Lyrical (planned).** The simulation
  pin, CI container, ROS 2 adapter comments and ros2_control template move to
  Lyrical (and its Gazebo pairing) once Lyrical's Nav2, ros2_control and
  Gazebo packages have been installed and run. Until then the image and the
  simulation target different distributions, and that is recorded, not hidden.

## Consequences

- One ROS distribution per OS release; Lyrical's support ends with Ubuntu 26.04's standard support.
- Robots get ROS 2 updates only as image updates, tested together with the OS.
- The common firewall drops inbound traffic except replies
  (`images/mkosi/common/mkosi.extra/etc/nftables.conf`), so DDS discovery
  between two computers does not work until a rule for the robot's network is
  added on the machine (`/var/lib/hannah-system/firewall/`; edition rules can
  only tighten). Graphs on one computer use loopback and are unaffected.
- Fast DDS being the RMW that `ros-base` installs on 26.04 is expected, not verified.

## Not validated

Nothing here has run. No ROS 2 Lyrical package has been installed from this
tree, no image has been built, `hal/ros2.py` and the watchdog have not run in
Gazebo or on a robot, the ros2_control skeleton has not been built with
colcon, the SROS 2 keystore has not been loaded by a DDS implementation
(blocked: no ROS 2 on the development machine), and no real-time latency has
been measured. Whether Ubuntu 26.04's real-time kernel is in the public
archive is unverified (ADR 0005). Nothing is safety certified.

## Alternatives

- Stay on Jazzy: would pin the robot edition to Ubuntu 24.04 and split it from the other editions.
- Kilted Kaiju: not long-term; ends December 2026.
- Build ROS 2 from source on another base: slow builds, no binary support.
- ROS 2 in a container on the robot: fine for applications, awkward for
  drivers, CAN and real time.
- Zenoh RMW instead of DDS: not evaluated yet; revisit when a robot's graph
  spans networks.
- A HANNAH middleware instead of ROS: rewrites Nav2 and every driver. Rejected.
