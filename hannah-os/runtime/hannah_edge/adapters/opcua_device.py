"""A machine or controller with an OPC UA server on the local network. It is polled: one Read for every point."""
from __future__ import annotations

from ..opcua import TYPES, NodeId, OpcUaClient, OpcUaError, is_bad, status_name
from .base import AdapterError, DeviceAdapter

RETRY_S = (2, 5, 15, 30)
INTEGER_LIMITS = {"SByte": (-2**7, 2**7 - 1), "Byte": (0, 2**8 - 1), "Int16": (-2**15, 2**15 - 1), "UInt16": (0, 2**16 - 1), "Int32": (-2**31, 2**31 - 1),
                  "UInt32": (0, 2**32 - 1), "Int64": (-2**63, 2**63 - 1), "UInt64": (0, 2**64 - 1)}
TYPE_NAMES = {number: name for name, number in TYPES.items()}


class OpcUaDevice(DeviceAdapter):
    NAME = "opcua"
    ABOUT = {
        "protocol": "OPC UA (opc.tcp, UA Binary)", "version": "1.04 services: Read, Write, Browse; SecurityPolicy None only",
        "authentication": "Anonymous only. A server without an anonymous token on its unsecured endpoint is refused",
        "encryption": "None: Sign and SignAndEncrypt are not implemented. A server that asks for them is refused, never downgraded. Local network addresses only, with no way to allow another",
        "reads": "The Value attribute of the nodes a profile lists (numeric, string, GUID or opaque NodeIds), as bool, integers, floats or text, with a scale",
        "writes": "The Value of one listed node, as the profile's declared type or the type last read; never a node the profile doesn't name",
        "rateLimit": "Polled no faster than once a second; one request at a time; every point in one Read",
        "errors": "Refused endpoints, bad status codes per node, service faults, timeouts and malformed or truncated answers are named; a broken connection is retried with a growing pause",
        "permissions": "network-local",
        "security": "Unsigned and unencrypted: anything on the machine's network can read and alter the traffic. Chunk, message and array sizes are bounded",
        "diagnostics": "Reachability, the endpoint refusal reason, the status code of each point, time since each point was read",
        "tested": "Against HANNAH's own OPC UA test server only. Not against any physical device, PLC or vendor server; interoperability with a real server is unverified",
        "notSupported": "Sign and SignAndEncrypt, user name and certificate sign-in, subscriptions, method calls, history, attributes other than Value, arrays and structures as points",
    }

    def __init__(self, device: dict, clock=None, client_id: str = ""):
        super().__init__(device, **({"clock": clock} if clock else {}))
        self._client = None
        self._attempts = 0
        self._next_try = 0.0
        self._next_poll = 0.0
        self._poll_s = max(1.0, float(device.get("pollS") or self.settings.get("pollS") or 5))
        self._types: dict = {}
        self._nodes: dict = {}
        for point in self.points.values():
            binding = (point.get("binding") or {}).get("node")
            if binding:
                try:
                    self._nodes[point["id"]] = NodeId.parse(binding.get("id"))
                except OpcUaError:
                    pass  # reported when read

    def start(self) -> None:
        self._connect()
        self.poll()

    def _connect(self) -> None:
        self._set_state("connecting")
        try:
            client = OpcUaClient(str(self.settings.get("host", "")), int(self.settings.get("port") or 4840), str(self.settings.get("path") or ""), timeout=4.0)
            client.connect()
        except OpcUaError as error:
            self._fail(error)
            return
        self._client = client
        self._attempts = 0

    def _fail(self, error: OpcUaError) -> None:
        if self._client:
            self._client.close()
        self._client = None
        self._attempts += 1
        self._next_try = self.clock() + RETRY_S[min(self._attempts, len(RETRY_S)) - 1]
        self._set_state("error", error.reason, str(error))

    def _read(self, point_ids: list) -> list:
        """Read the listed points in one request. Returns problems with single points; raises when the connection failed."""
        wanted = [point_id for point_id in point_ids if point_id in self._nodes]
        problems = [f"{self.points[point_id].get('name') or point_id}: the NodeId isn't valid" for point_id in point_ids if point_id not in self._nodes and (self.points[point_id].get("binding") or {}).get("node")]
        if not wanted:
            return problems
        results = self._client.read([self._nodes[point_id] for point_id in wanted])
        for point_id, result in zip(wanted, results):
            point = self.points[point_id]
            if is_bad(result["status"]):
                problems.append(f"{point.get('name') or point_id}: {status_name(result['status'])}")
                continue
            if result["type"] in TYPE_NAMES:
                self._types[point_id] = TYPE_NAMES[result["type"]]
            value = result["value"]
            if isinstance(value, dict) and "text" in value:
                value = value["text"]  # LocalizedText
            if isinstance(value, (list, dict, tuple, bytes)) or value is None:
                self.rejected += 1
                problems.append(f"{point.get('name') or point_id}: not a single value")
                continue
            self._record(point_id, value, point["binding"]["node"])
        return problems

    def poll(self) -> None:
        now = self.clock()
        if self._client and self._client.renewal_due():
            self._client.close()
            self._client = None
            self._next_try = now
        if not self._client:
            if now < self._next_try:
                return
            self._connect()
            if not self._client:
                return
        if now < self._next_poll:
            return
        self._next_poll = now + self._poll_s
        try:
            problems = self._read(list(self.points))
        except OpcUaError as error:
            self._fail(error)
            return
        if problems and not self._readings:
            self._set_state("error", "bad-status", "; ".join(problems)[:300])
        elif problems:
            self._set_state("online", "partial", "; ".join(problems)[:300])
        else:
            self._set_state("online")

    def has_feedback(self, point_id: str) -> bool:
        return point_id in self._nodes

    def refresh(self, point_id: str) -> None:
        if self._client and point_id in self._nodes:
            try:
                self._read([point_id])
            except OpcUaError:
                pass

    def write(self, point_id: str, value) -> None:
        point, value = self.point_for_write(point_id, value)
        binding = (point.get("binding") or {}).get("node") or {}
        if point_id not in self._nodes:
            raise AdapterError(f"The profile has no valid node for {point.get('name') or point_id}.", "not-writable")
        if not self._client:
            raise AdapterError("The server isn't connected.", "offline")
        scaled = point["type"] == "number"
        if point["type"] == "enum":
            value = (binding.get("values") or {}).get(value, value)
        elif point["type"] == "boolean" and ("on" in binding or "off" in binding):
            value = binding.get("on") if value else binding.get("off")
        type_name = binding.get("type") or self._types.get(point_id)
        if not type_name:
            self.refresh(point_id)
            type_name = self._types.get(point_id)
        if type_name not in TYPES:
            raise AdapterError(f"The type of {point.get('name') or point_id} isn't known yet, so nothing was written.", "bad-type")
        try:
            if type_name == "Boolean":
                if not isinstance(value, bool):
                    raise AdapterError(f"{point.get('name') or point_id} is a Boolean node; only on or off can be written.", "bad-value")
                sent = value
            elif type_name == "String":
                sent = str(value)
            else:
                number = (value - binding.get("offset", 0)) / (binding.get("scale", 1) or 1) if scaled else float(value)
                if type_name in INTEGER_LIMITS:
                    sent = int(round(number))
                    low, high = INTEGER_LIMITS[type_name]
                    if not low <= sent <= high:
                        raise AdapterError(f"The value doesn't fit the node's {type_name}.", "bad-value")
                else:
                    sent = float(number)
            self._client.write(self._nodes[point_id], type_name, sent)
        except (TypeError, ValueError, OverflowError):
            raise AdapterError(f"The value doesn't fit the node's {type_name}.", "bad-value") from None
        except OpcUaError as error:
            if error.reason not in ("refused", "bad-status", "bad-value", "bad-type"):
                self._fail(error)
            raise AdapterError(str(error), error.reason) from None

    def stop(self) -> None:
        if self._client:
            self._client.close()
            self._client = None
        self._set_state("stopped")
