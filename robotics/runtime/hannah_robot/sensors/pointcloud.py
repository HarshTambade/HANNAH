"""Stereo depth and 3-D lidar, as one interface: a point cloud reduced to the nearest obstacle per sector.

Whatever produces the points (a stereo camera's depth, a 3-D lidar's driver,
a ROS 2 PointCloud2 subscriber) stays behind a source whose read() returns
the points of one frame as (x, y, z) in metres in the robot's frame (x ahead,
y left, z up, origin on the floor under the sensor's mount), or None when no
new frame has arrived; it raises when the device can't be read. No vendor
SDK is assumed or wrapped here.

The summary keeps what the obstacle logic needs and drops the rest:

  - points below `min_z` (the floor) and above `max_z` (overhead, clear of
    the robot) are not obstacles;
  - points nearer than `min_range` (the robot's own body, the sensor's blind
    zone) and farther than `max_range` are dropped;
  - the circle around the robot is cut into `sectors`; each sector's
    distance is that of its `min_points`-th nearest point, so one stray
    point (speckle in a stereo depth image, a lidar's dust return) doesn't
    stop the robot, while any real object, which gives many points, does;
  - nearestAheadM is the same over the points within `ahead_deg` of straight
    ahead.
"""
from __future__ import annotations

import heapq
import math
import time
from typing import Iterable, Protocol

from .base import SensorChannel, finite


class PointSource(Protocol):
    def read(self) -> Iterable[tuple[float, float, float]] | None: ...


def summarize(points: Iterable, *, sectors: int = 12, min_z: float = 0.05, max_z: float = 1.8, min_range: float = 0.1, max_range: float = 10.0, ahead_deg: float = 30.0, min_points: int = 3, max_points: int = 300_000) -> dict:
    """Reduce one frame of points. Malformed points are counted and skipped."""
    k = max(1, int(min_points))
    nearest: list[list[float]] = [[] for _ in range(sectors)]   # per sector, the k smallest distances (max-heap by negation)
    ahead: list[float] = []
    used = skipped = total = 0
    ahead_rad = math.radians(ahead_deg)
    for point in points:
        total += 1
        if total > max_points:
            break
        try:
            x, y, z = float(point[0]), float(point[1]), float(point[2])
        except (TypeError, ValueError, IndexError):
            skipped += 1
            continue
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            skipped += 1   # a stereo camera marks "no depth" as NaN or inf
            continue
        if not min_z <= z <= max_z:
            continue
        distance = math.hypot(x, y)
        if not min_range <= distance <= max_range:
            continue
        used += 1
        bearing = math.atan2(y, x)
        sector = int(((bearing + math.pi) / (2 * math.pi)) * sectors) % sectors
        for bucket, keep in ((nearest[sector], True), (ahead, abs(bearing) <= ahead_rad)):
            if not keep:
                continue
            if len(bucket) < k:
                heapq.heappush(bucket, -distance)
            elif distance < -bucket[0]:
                heapq.heapreplace(bucket, -distance)
    width = 360.0 / sectors
    out = []
    for index, bucket in enumerate(nearest):
        start = -180.0 + index * width
        out.append({"fromDeg": round(start, 1), "toDeg": round(start + width, 1), "nearestM": round(-bucket[0], 3) if len(bucket) >= k else None})
    return {
        "sectors": out,
        "nearestAheadM": round(-ahead[0], 3) if len(ahead) >= k else None,
        "points": used, "skippedPoints": skipped, "truncated": total > max_points,
    }


class PointCloudSensor(SensorChannel):
    """A depth camera or a 3-D lidar, reporting its nearest obstacles per sector."""

    proximity = True

    def __init__(self, sensor_id: str, source: PointSource | None = None, *, kind: str = "depth", stale_after_s: float = 0.5, clock=time.time, frame: str = "depth_link", source_name: str = "hardware", description: str = "", **summary):
        if kind not in ("depth", "stereo-depth", "3d-lidar"):
            raise ValueError("kind is depth, stereo-depth or 3d-lidar")
        super().__init__(sensor_id, stale_after_s=stale_after_s, clock=clock, frame=frame, source=source_name, description=description or f"{kind} point cloud, summarized per sector")
        self.kind = kind
        self.source_obj = source
        self.summary_options = summary
        for name in ("min_z", "max_z", "min_range", "max_range", "ahead_deg"):
            if name in summary and not finite(summary[name]):
                raise ValueError(f"{name} must be a number")

    def take(self, points, measured_at: float | None = None) -> None:
        if points is None:
            return
        try:
            summary = summarize(points, **self.summary_options)
        except TypeError:
            self.reject("not a sequence of points")
            return
        self.accept(summary, measured_at)

    def poll(self) -> None:
        if self.source_obj is None:
            return
        try:
            points = self.source_obj.read()
        except Exception as error:  # noqa: BLE001
            self.fault(f"the point source failed ({type(error).__name__})")
            return
        self.take(points)

    def describe(self) -> dict:
        sectors = self.summary_options.get("sectors", 12)
        return {**super().describe(), "messageType": "sensor_msgs/msg/PointCloud2 (summarized)", "resolution": f"nearest obstacle in {sectors} sectors"}
