"""Unit and simulation tests for the extra sensor drivers (3.1c): GNSS, ultrasonic, force/torque, pressure, depth / 3-D lidar.

Parsing, health and staleness run on a hand-moved clock; serial lines run on a
pseudo-terminal (os.openpty). The safety tests drive the runtime and HANNAH's
built-in simulator. No physical sensor was used for any of this.
"""
import math
import os
import unittest

from hannah_robot.profile import local_safety
from hannah_robot.runtime import Runtime
from hannah_robot.sensors import (EchoTimingUltrasonic, ForceTorqueSensor, GnssReceiver, MaxbotixSerial, NmeaError, PointCloudSensor,
                                  PressureSensor, SensorSuite, SerialLine, altitude_m, nearest_ahead, parse_maxbotix, summarize)
from hannah_robot.sensors import nmea
from hannah_robot.sensors.serial_line import LineSplitter
from hannah_robot.sensors.suite import from_profile
from hannah_robot.sensors.ultrasonic import UltrasonicError

from .helpers import Bench, simulator, world

GGA = "$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47"
RMC = nmea.with_checksum("GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W")
GSA = nmea.with_checksum("GPGSA,A,3,04,05,,09,12,,,24,,,,,2.5,1.3,2.1")


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class Nmea(unittest.TestCase):
    def test_gga_rmc_gsa_parse_with_checksum_verified(self):
        kind, gga = nmea.parse(GGA)
        self.assertEqual(kind, "GGA")
        self.assertAlmostEqual(gga["latitude"], 48 + 7.038 / 60, places=6)
        self.assertAlmostEqual(gga["longitude"], 11 + 31.0 / 60, places=6)
        self.assertEqual((gga["fixQuality"], gga["satellites"], gga["hdop"], gga["altitudeM"]), (1, 8, 0.9, 545.4))
        _, rmc = nmea.parse(RMC)
        self.assertTrue(rmc["valid"])
        self.assertAlmostEqual(rmc["speedMps"], 22.4 * 0.514444, places=3)
        self.assertEqual(rmc["date"], "1994-03-23")
        _, gsa = nmea.parse(GSA)
        self.assertEqual((gsa["fixType"], gsa["pdop"], gsa["hdop"], gsa["vdop"], len(gsa["satellitesUsed"])), ("3d", 2.5, 1.3, 2.1, 5))

    def test_southern_and_western_hemispheres_are_negative(self):
        _, gga = nmea.parse(nmea.with_checksum("GNGGA,010203.00,3352.000,S,15112.000,W,2,10,0.8,10.0,M,0.0,M,,"))
        self.assertLess(gga["latitude"], 0)
        self.assertLess(gga["longitude"], 0)

    def test_bad_input_is_rejected_whole(self):
        bad = [
            GGA[:-2] + "00",                                   # wrong checksum
            GGA.split("*")[0],                                 # no checksum
            GGA[:-2] + "ZZ",                                   # not hex
            "GPGGA,123519*47",                                 # no $
            "$GP\x00GA,1*00",                                  # control character
            b"$GPGGA,\xff\xfe*00",                             # not ASCII
            nmea.with_checksum("GPGGA,123519,4807.038,N"),     # too few fields
            nmea.with_checksum("GPGGA,123519,4807.038,Q,01131.000,E,1,08,0.9,545.4,M,46.9,M,,"),   # hemisphere
            nmea.with_checksum("GPGGA,123519,4877.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,"),   # 77 minutes
            nmea.with_checksum("GPGGA,123519,,,,,1,08,0.9,545.4,M,46.9,M,,"),                      # fix without a position
            nmea.with_checksum("GPRMC,123519,X,4807.038,N,01131.000,E,0,0,230394,,"),               # status
            nmea.with_checksum("GPGSA,A,7,,,,,,,,,,,,,1,1,1"),                                       # fix type
            "$" + "A" * 120 + "*00",                            # too long
        ]
        for line in bad:
            with self.assertRaises(NmeaError, msg=repr(line)):
                nmea.parse(line)
        self.assertIsNone(nmea.parse(nmea.with_checksum("GPGSV,1,1,00")), "a well-formed sentence of another type is ignored")

    def test_receiver_merges_sentences_and_counts_rejects(self):
        clock = Clock()
        gnss = GnssReceiver("gnss", clock=clock)
        gnss.feed_bytes(b"garbage\r\n" + GGA[:-2].encode() + b"00\r\n")
        self.assertEqual(gnss.health(), "stale")
        self.assertEqual((gnss.counters["garbage"], gnss.counters["badChecksum"]), (1, 1))
        # Partial lines wait for the rest.
        for chunk in (GGA[:10], GGA[10:40], GGA[40:] + "\r", "\n" + GSA + "\r\n" + RMC + "\r\n"):
            gnss.feed_bytes(chunk.encode())
        report = gnss.report()
        self.assertTrue(report["ok"], report)
        self.assertEqual((report["fixType"], report["satellites"], report["hdop"]), ("3d", 8, 1.3))
        self.assertIn("speedMps", report)

    def test_no_fix_and_void_rmc_are_not_ok_and_carry_no_position(self):
        gnss = GnssReceiver("gnss", clock=Clock())
        gnss.feed_bytes(nmea.with_checksum("GPGGA,123519,4807.038,N,01131.000,E,0,00,99.9,,,,,,").encode() + b"\r\n")
        report = gnss.report()
        self.assertEqual((report["ok"], report["health"], report["problem"]), (False, "fresh", "no satellite fix"))
        self.assertNotIn("latitude", report)
        gnss = GnssReceiver("gnss", clock=Clock())
        gnss.feed_bytes(nmea.with_checksum("GPRMC,123519,V,,,,,,,230394,,").encode() + b"\r\n")
        self.assertEqual(gnss.report()["problem"], "no satellite fix")

    def test_silence_makes_the_fix_stale_and_a_frozen_fix_time_is_stale_too(self):
        clock = Clock()
        gnss = GnssReceiver("gnss", stale_after_s=2.0, clock=clock)
        gnss.feed_bytes((GGA + "\r\n").encode())
        self.assertTrue(gnss.report()["ok"])
        clock.now += 2.5
        report = gnss.report()
        self.assertEqual((report["ok"], report["health"]), (False, "stale"))
        self.assertNotIn("latitude", report, "a stale reading carries no value")
        # Sentences keep coming, but always with the same UTC time: a receiver repeating an old fix.
        for _ in range(4):
            gnss.feed_bytes((GGA + "\r\n").encode())
            clock.now += 1.0
        gnss.feed_bytes((GGA + "\r\n").encode())
        report = gnss.report()
        self.assertFalse(report["ok"])
        self.assertTrue(report["staleFix"])
        self.assertIn("stale fix", report["problem"])

    def test_hdop_limit(self):
        gnss = GnssReceiver("gnss", max_hdop=0.5, clock=Clock())
        gnss.feed_bytes((GGA + "\r\n").encode())
        self.assertIn("HDOP", gnss.report()["problem"])

    def test_over_a_pseudo_terminal_with_a_split_line_and_a_hangup(self):
        master, slave = os.openpty()
        try:
            gnss = GnssReceiver("gnss", SerialLine(os.ttyname(slave), 9600))
            os.write(master, GGA[:25].encode())
            gnss.poll()
            self.assertEqual(gnss.health(), "stale")
            os.write(master, (GGA[25:] + "\r\n").encode())
            gnss.poll()
            self.assertEqual(gnss.health(), "fresh")
            os.close(master)
            master = None
            gnss.poll()
            self.assertEqual(gnss.health(), "fault")
        finally:
            if master is not None:
                os.close(master)
            os.close(slave)
            gnss.close()

    def test_a_port_that_does_not_exist_is_a_fault_not_a_crash(self):
        gnss = GnssReceiver("gnss", SerialLine("/dev/does-not-exist-hannah", 9600))
        gnss.poll()
        self.assertEqual(gnss.report()["health"], "fault")


class Ultrasonic(unittest.TestCase):
    def test_maxbotix_frames_by_unit(self):
        self.assertAlmostEqual(parse_maxbotix(b"R1234\r", "mm"), 1.234)
        self.assertAlmostEqual(parse_maxbotix("R100", "in"), 2.54)
        self.assertAlmostEqual(parse_maxbotix("R250", "cm"), 2.5)
        for frame in ("R12", "R12345", "X1234", "R12a4", b"R\xff234", ""):
            with self.assertRaises(UltrasonicError, msg=repr(frame)):
                parse_maxbotix(frame, "mm")

    def test_stream_with_banner_garbage_partial_frames_and_no_echo(self):
        sonar = MaxbotixSerial("sonar", unit="mm", min_range=0.3, max_range=5.0, clock=Clock())
        sonar.feed_bytes(b"HRLV-MaxSonar-EZ\rPN:MB1003\rCopyright 2011\rR08")
        self.assertEqual(sonar.health(), "stale")
        sonar.feed_bytes(b"50\r")
        self.assertEqual(sonar.report()["nearestAheadM"], 0.85)
        sonar.feed_bytes(b"R0200\r")   # nearer than it can see: reported at its minimum
        self.assertEqual(sonar.report()["rangeM"], 0.3)
        sonar.feed_bytes(b"R5000\r")   # its maximum: nothing in range
        report = sonar.report()
        self.assertTrue(report["ok"])
        self.assertTrue(report["noEcho"])
        self.assertIsNone(report["nearestAheadM"])
        self.assertEqual(sonar.splitter.dropped, 3, "the power-up banner lines are too long to be frames")
        sonar.feed_bytes(b"R12x4\r")
        self.assertEqual(sonar.counters["garbage"], 1)
        self.assertTrue(sonar.report()["noEcho"], "garbage changes nothing")

    def test_over_a_pseudo_terminal(self):
        master, slave = os.openpty()
        try:
            sonar = MaxbotixSerial("sonar", SerialLine(os.ttyname(slave), 9600), unit="mm")
            os.write(master, b"R1500\r")
            sonar.poll()
            self.assertEqual(sonar.report()["rangeM"], 1.5)
        finally:
            sonar.close()
            os.close(master)
            os.close(slave)

    def test_a_rear_facing_sensor_is_not_ahead(self):
        sonar = MaxbotixSerial("rear", bearing_deg=180.0, clock=Clock())
        sonar.feed_bytes(b"R0500\r")
        self.assertIsNone(sonar.report()["nearestAheadM"])

    def test_echo_timing_through_a_pluggable_reader(self):
        class Reader:
            value = 2 * 1.0 / 343.0
            def echo_seconds(self):
                if isinstance(self.value, Exception):
                    raise self.value
                return self.value
        reader, clock = Reader(), Clock()
        sonar = EchoTimingUltrasonic("sonar", reader, clock=clock)
        sonar.poll()
        self.assertAlmostEqual(sonar.report()["rangeM"], 1.0, places=3)
        reader.value = None
        sonar.poll()
        self.assertTrue(sonar.report()["noEcho"])
        reader.value = OSError("gpio busy")
        sonar.poll()
        self.assertEqual(sonar.report()["health"], "fault")
        reader.value = 2 * 0.5 / 343.0
        sonar.poll()
        self.assertEqual(sonar.report()["health"], "fresh", "a reader that works again recovers")
        reader.value = float("nan")
        sonar.poll()
        self.assertEqual(sonar.counters["rejected"], 1)
        clock.now += 1.0
        self.assertEqual(sonar.report()["health"], "stale")


class ForceTorque(unittest.TestCase):
    def test_tare_limits_and_saturation(self):
        clock = Clock()
        ft = ForceTorqueSensor("ft", limits={"fz": 20.0}, max_force_n=30.0, max_torque_nm=2.0, saturation=500.0, clock=clock)
        self.assertIn("no fresh reading", ft.tare())
        ft.take((1.0, -2.0, 5.0, 0.1, 0.0, 0.0))
        self.assertEqual(ft.tare(), "")
        report = ft.report()
        self.assertEqual((report["fx"], report["fz"], report["forceN"], report["tared"]), (0.0, 0.0, 0.0, True))
        ft.take((1.0, -2.0, 30.0, 0.1, 0.0, 0.0))     # 25 N on z after the bias
        self.assertEqual(ft.report()["limitExceeded"], ["fz"])
        self.assertFalse(ft.within_limits())
        ft.take((1.0, -2.0, 5.0, 3.0, 0.0, 0.0))
        self.assertEqual(ft.report()["limitExceeded"], ["torque"])
        ft.take((1, 2, 3))
        ft.take((1, 2, 3, 4, 5, float("inf")))
        self.assertEqual(ft.counters["rejected"], 2)
        ft.take((600.0, 0, 0, 0, 0, 0))
        self.assertEqual(ft.report()["health"], "fault")
        clock.now += 5
        ft.take((1.0, -2.0, 5.0, 0.1, 0.0, 0.0))
        self.assertTrue(ft.within_limits())


class Pressure(unittest.TestCase):
    def test_altitude_and_reference(self):
        self.assertAlmostEqual(altitude_m(101325.0), 0.0, places=6)
        self.assertAlmostEqual(altitude_m(100000.0), 110.9, delta=0.2)
        baro = PressureSensor("baro", clock=Clock())
        baro.take(95000.0, 18.5)
        self.assertAlmostEqual(baro.report()["altitudeM"], altitude_m(95000.0), places=1)
        self.assertEqual(baro.set_reference(), "")
        self.assertEqual(baro.report()["altitudeM"], 0.0)
        self.assertIn("plausible", baro.set_reference(5.0))

    def test_implausible_values_fault_and_nan_is_rejected(self):
        baro = PressureSensor("baro", clock=Clock())
        baro.take(float("nan"))
        self.assertEqual(baro.counters["rejected"], 1)
        baro.take(2000.0)
        self.assertEqual(baro.report()["health"], "fault")


class PointCloud(unittest.TestCase):
    def test_sectors_floor_speckle_and_missing_depth(self):
        wall = [(1.5, y / 10.0, z) for y in range(-3, 4) for z in (0.2, 0.6)]
        floor = [(0.5, 0.0, 0.0)] * 10
        speckle = [(0.4, 0.0, 0.5)]
        no_depth = [(math.nan, math.nan, math.nan), (math.inf, 0, 0), "junk"]
        left = [(0.0, 0.8, 0.3)] * 3
        summary = summarize(wall + floor + speckle + no_depth + left, sectors=8)
        self.assertAlmostEqual(summary["nearestAheadM"], 1.5, places=2)
        self.assertEqual(summary["skippedPoints"], 3)
        by_sector = {(item["fromDeg"], item["toDeg"]): item["nearestM"] for item in summary["sectors"]}
        self.assertAlmostEqual(by_sector[(90.0, 135.0)], 0.8, places=3)
        self.assertIsNone(by_sector[(-180.0, -135.0)])

    def test_source_failure_and_staleness(self):
        class Source:
            fail = False
            def read(self):
                if self.fail:
                    raise IOError("usb reset")
                return [(1.0, 0.0, 0.5)] * 3
        clock, source = Clock(), Source()
        depth = PointCloudSensor("depth", source, kind="3d-lidar", clock=clock)
        depth.poll()
        self.assertEqual(depth.report()["nearestAheadM"], 1.0)
        source.fail = True
        depth.poll()
        self.assertEqual(depth.report()["health"], "fault")
        self.assertIsNone(nearest_ahead({"depth": depth.report()}), "a faulted sensor tells nothing about what is ahead")
        with self.assertRaises(ValueError):
            PointCloudSensor("x", kind="sonar")


class Suite(unittest.TestCase):
    def test_profile_entries(self):
        suite = from_profile([{"id": "gnss", "driver": "nmea", "port": "/dev/null-x"}, {"id": "s", "driver": "maxbotix", "port": "/dev/null-y", "unit": "in"}])
        self.assertEqual([item["type"] for item in suite.describe()], ["gnss", "ultrasonic"])
        suite.poll()
        self.assertEqual({report["health"] for report in suite.reports().values()}, {"fault"})
        with self.assertRaises(ValueError):
            from_profile([{"id": "x", "driver": "vendor-sdk", "port": "/dev/x"}])

    def test_line_splitter_drops_overlong_runs(self):
        splitter = LineSplitter(b"\r\n", max_length=8)
        self.assertEqual(splitter.feed(b"0123456789abcdef\rR1\r"), [b"R1"])
        self.assertEqual(splitter.dropped, 1)


class FakeEcho:
    def __init__(self):
        self.distance = None
        self.error = None

    def echo_seconds(self):
        if self.error:
            raise self.error
        return None if self.distance is None else 2.0 * self.distance / 343.0


def bench_with_sonar():
    bench = Bench()
    echo = FakeEcho()
    sonar = EchoTimingUltrasonic("sonar_front", echo, min_range=0.02, max_range=4.0, clock=lambda: bench.now)
    suite = SensorSuite([sonar], clock=lambda: bench.now)
    bench.runtime = Runtime(bench.sim, bench.guard, local_safety(bench.sim, suite), link_timeout=5.0, clock=lambda: bench.now, sensors=suite)
    return bench, echo


PLACES = world()["places"]
GOAL = {"x": PLACES["shelves"]["x"], "y": PLACES["shelves"]["y"], "tolerance": 0.25}


class SafetyIntegration(unittest.TestCase):
    def test_suite_sensors_reach_the_state_and_a_blind_required_sensor_refuses_motion(self):
        bench, echo = bench_with_sonar()
        echo.error = OSError("no echo pin")
        bench.run(0.2)
        state = bench.state()
        self.assertEqual(state["sensors"]["sonar_front"]["health"], "fault")
        signed = bench.command("navigate_to", GOAL)
        bench.exchange(signed)
        bench.run(0.2)
        self.assertEqual(bench.statuses(signed["missionId"]), ["rejected"])
        self.assertIn("required sensor sonar_front", bench.reports(signed["missionId"])[-1]["reason"])
        self.assertEqual(bench.sim.travelled, 0.0)

    def test_an_obstacle_inside_the_stop_distance_stops_a_mission_through_the_runtime(self):
        bench, echo = bench_with_sonar()
        signed = bench.command("navigate_to", GOAL)
        bench.exchange(signed)
        bench.run(10.0, until=lambda: bench.sim.v > 0.1)
        self.assertGreater(bench.sim.v, 0.1)
        echo.distance = 0.1   # something the planner didn't see, right in front of the sonar
        bench.run(1.5)
        self.assertEqual(bench.statuses(signed["missionId"])[-1], "failed")
        self.assertIn("stop distance", bench.reports(signed["missionId"])[-1]["reason"])
        self.assertIn("obstacle-stop", bench.events())
        self.assertLess(abs(bench.sim.v), 0.01)

    def test_manual_control_stops_and_slows_for_what_is_ahead_and_may_back_away(self):
        bench, echo = bench_with_sonar()
        bench.exchange(bench.mode("manual", session="to_1", deadman_ms=500))
        bench.run(0.1)

        def drive(linear, seconds=1.0):
            for _ in range(int(seconds / 0.1)):
                bench.seq_teleop = getattr(bench, "seq_teleop", 0) + 1
                bench.runtime.link_ok({"commands": [bench.teleop("to_1", bench.seq_teleop, linear)]})
                for _ in range(2):
                    bench.now += 0.05
                    bench.runtime.tick(0.05)

        echo.distance = 0.15
        drive(0.3)
        self.assertLess(bench.sim.travelled, 0.01)
        self.assertIn("stop distance", bench.state()["teleop"]["reason"])
        drive(-0.2)
        self.assertGreater(bench.sim.travelled, 0.05, "backing away is allowed")
        echo.distance = 0.5
        drive(0.4)
        self.assertLessEqual(bench.state()["teleop"]["linear"], 0.15 + 1e-9)
        self.assertLessEqual(bench.sim.v, 0.15 + 1e-6)

    def test_force_over_its_limit_refuses_arm_motion(self):
        from hannah_robot.safety import LocalSafety
        safety = LocalSafety({"workspace": {"polygon": [[-1, -1], [1, -1], [1, 1], [-1, 1]]}}, ["grasp_object"], force_sensors=["wrist_ft"])
        state = {"sensors": {"wrist_ft": {"ok": True, "limitExceeded": ["fz"]}}}
        self.assertIn("over its limit", safety.check("grasp_object", {"object": "cup"}, state).reason)
        state["sensors"]["wrist_ft"] = {"ok": False, "health": "stale"}
        self.assertFalse(safety.check("grasp_object", {"object": "cup"}, state).ok)
        state["sensors"]["wrist_ft"] = {"ok": True, "limitExceeded": []}
        self.assertTrue(safety.check("grasp_object", {"object": "cup"}, state).ok)


class Simulated(unittest.TestCase):
    def test_extra_sensors_are_opt_in_and_report_through_their_drivers(self):
        self.assertNotIn("gnss", simulator("home").state()["sensors"])
        sim = simulator("home", extraSensors=True)
        sim.advance(1.0)
        sensors = sim.state()["sensors"]
        for name in ("sonar_front", "depth", "gnss", "barometer", "force_torque"):
            self.assertTrue(sensors[name]["ok"], (name, sensors[name]))
            self.assertEqual(sensors[name]["source"], "simulated")
        self.assertEqual({item["id"] for item in sim.describe()["sensors"]}, set(sensors))
        self.assertEqual(sensors["gnss"]["fixQuality"], 1)

    def test_depth_feeds_the_simulated_navigators_braking(self):
        sim = simulator("home", extraSensors=["depth"])
        cx, cy = sim.x + math.cos(sim.yaw) * 1.0, sim.y + math.sin(sim.yaw) * 1.0
        sim.place_obstacle({"name": "box", "x": cx - 0.15, "y": cy - 0.15, "w": 0.3, "h": 0.3})
        sim.advance(0.15)
        sim.ranges = [8.0] * len(sim.ranges)    # as if the planar lidar missed it (a low object)
        ahead = nearest_ahead(sim._extra_reports())
        self.assertIsNotNone(ahead)
        self.assertLess(ahead[0], 1.0)
        self.assertEqual(sim._clear_ahead(), ahead[0], "the navigator brakes for what the depth sensor sees")

    def test_a_faulted_simulated_proximity_sensor_refuses_motion(self):
        sim = simulator("home", extraSensors=["sonar_front"])
        sim.sensor_faults = {"sonar_front"}
        sim.advance(0.5)
        state = sim.state()
        self.assertEqual(state["sensors"]["sonar_front"]["problem"], "not reporting")
        decision = local_safety(sim).check("navigate_to", {**sim.world["places"]["bedroom"], "tolerance": 0.25}, state)
        self.assertFalse(decision.ok)
        self.assertIn("sonar_front", decision.reason)


if __name__ == "__main__":
    unittest.main()
