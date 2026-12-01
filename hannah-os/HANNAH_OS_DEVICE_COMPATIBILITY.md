# HANNAH OS — device compatibility

What HANNAH can reach today, how sure anyone can be about a given device, and how a device is described.

**Today: no physical device has been tested, and no profile for a real product ships.** HANNAH does not promise that a device works because it has a manual, a QR code or a familiar protocol.

## Compatibility levels

Every profile is shown with one of these. The level is computed from evidence in the profile (`server/devices/profiles.js`, `compatibility()`); a profile cannot declare its own.

| Level | What it means | How a profile gets it |
|---|---|---|
| **Plug and play** | Tested on the device itself and published by someone you trust | Tests at "physical" or "hardware-in-the-loop" level, all passing, with evidence, **and** a valid signature from a key you trust. **Nothing has this level today** |
| **Guided setup** | You described the device yourself | Built in the Hardware Studio. HANNAH checks the connection and what it hears, not whether your description is right |
| **Experimental** | Written from documentation; not tested on the device | A profile proposed from a manual, or a published one without hardware tests or without a trusted signature. Passing the hub's check does not raise it |
| **Simulation** | A simulated device | The four profiles that ship. They prove nothing about any product |
| **Developer required** | The hub can't speak this protocol yet | The profile names a protocol in the "not built" list, or one the chosen hub's software lacks |
| **Unsupported** | HANNAH doesn't know the protocol, or the profile says it can't be integrated safely | |

## Protocols

| Protocol | State | Tested against | Notes |
|---|---|---|---|
| **MQTT 3.1.1** | Available | HANNAH's own test broker, and aedes (a broker HANNAH didn't write) | QoS 0 and 1, TLS, user name and password. No QoS 2, no MQTT 5, no client certificates. Unencrypted only to a broker on the local network |
| **Modbus TCP** | Available | HANNAH's own test server | Function codes 1 to 6 and 16; 16- and 32-bit integers and 32-bit floats in either word order. Local network addresses only: the protocol has no sign-in and no encryption |
| **HTTP on the local network** | Available | A local test server | JSON answers, optional Basic sign-in. Redirects are not followed |
| **OPC UA** (opc.tcp, UA Binary) | Available, SecurityPolicy None only | HANNAH's own OPC UA test server. No real server, PLC or vendor stack | Read and Write of the Value attribute of numeric, string, GUID and opaque NodeIds; Browse; anonymous sign-in. **Sign and SignAndEncrypt are not implemented**: a server that offers only signed or encrypted endpoints, or no anonymous sign-in, is refused with the reason, never downgraded. Local network addresses only. No subscriptions, method calls or user-name sign-in |
| **Matter**, through python-matter-server | Available, **needs hardware validation** | A fake server in HANNAH's tests that answers like python-matter-server's WebSocket API. No real controller, radio or device | Lists nodes, reads attributes (endpoint/cluster/attribute), follows attribute updates, sends cluster commands (such as OnOff) and attribute writes. The hub has no Matter stack: python-matter-server owns the fabric and the radio, and **commissioning stays there** |
| **Z-Wave**, through Z-Wave JS server | Available, **needs hardware validation** | A fake server in HANNAH's tests that answers like zwave-js-server's WebSocket API. No real controller stick or device | start_listening, the node list, get and set value (command class, endpoint, property, property key), value-updated events, dead/alive status. Inclusion, exclusion and security keys stay in Z-Wave JS |
| **Modbus RTU** (serial line) | Available, **needs hardware validation** | A simulated slave on a pseudo-terminal in HANNAH's tests. No RS-485 adapter, real line timing or physical device | The port is opened with termios (1200 to 115200 baud, none/even/odd parity, 1 or 2 stop bits, 8 data bits, raw mode) and locked. CRC-16/Modbus on every frame; a wrong CRC is refused. 3.5 characters of silence before each request; one deadline for the whole exchange. Function codes 1 to 6 and 16 with the Modbus TCP point mapping. No broadcasts, no Modbus ASCII; the 1.5-character gap inside a frame isn't enforced; the serial adapter must switch RS-485 direction itself |
| **Zigbee**, through Zigbee2MQTT | Available, **needs hardware validation** | A fake Zigbee2MQTT bridge on HANNAH's own test broker. No real Zigbee2MQTT, coordinator or device | Reads the device's JSON state on `<base>/<name>`, writes listed properties to `.../set`, asks `.../get` on connect and to confirm a write, follows `bridge/state`, `bridge/devices` and availability; the base topic is a setting. **Pairing stays in Zigbee2MQTT**: the adapter never sends permit join; a separate call can open it only when a person asks, for 1 to 254 seconds (Zigbee2MQTT 2.x request) |
| **Bluetooth LE** (GATT), through BlueZ | Available on Linux only, **needs hardware validation** | Fake `gdbus` and `bluetoothctl` programs in HANNAH's tests. No BlueZ, radio or device | Time-limited scan (`bluetoothctl --timeout`, at most 15 s), connect, read and write characteristics by UUID (optionally within a service), notifications through `gdbus monitor`. Values as uint8/16/32, int8/16/32, float32/64 or UTF-8, either byte order, from a byte position. Every command is an argument list, never a shell. Refused on any other system. No pairing or bonding (pair with bluetoothctl first), descriptors or long writes |
| Raw serial, USB device control, GPIO/I2C/SPI, CoAP | Not built | | USB discovery only lists metadata from sysfs; it does not open a USB device or provide a USB protocol adapter. Each protocol needs a driver or library on the hub |
| CAN | Out of scope | | Belongs under a machine's own controller |
| ROS 2 | Robots only | | See `docs/robotics` |

Modbus RTU, Zigbee and Bluetooth LE are tested only against simulators and fakes HANNAH wrote (a pty slave, a fake bridge, fake BlueZ tools), so none of the three is verified: each needs one real device checked end to end by a person with the hardware before it is called tested.

Matter and Z-Wave use a WebSocket client the hub carries itself (RFC 6455: masked frames, ping/pong, the closing handshake, an 8 MiB message limit); plain `ws://` only to an address on the local network. Neither has been run against the real controller program or a radio from this repository, so neither is verified: a person with the hardware has to check one real device end to end before either is called tested.

Each adapter declares what it is (`hannah-os/runtime/hannah_edge/adapters/*.py`, `ABOUT`): protocol and version, sign-in, encryption, what it reads and writes, limits, errors, security notes, diagnostics, how far it was tested and what it doesn't support. The hub sends this when it enrolls.

## Profiles that ship

| Profile | Protocol | Points | Level |
|---|---|---|---|
| Simulated room sensor | MQTT | temperature, humidity, light level (read) | Simulation |
| Simulated fan | MQTT | power (read and change) | Simulation |
| Simulated dimmable lamp | MQTT | power, brightness 0 to 100 % (read and change) | Simulation |
| Simulated power meter with relay | Modbus TCP | voltage, power (read); power limit, load relay (read and change, elevated risk) | Simulation |

Source: `hannah-os/profiles/*.json`. The server ships a generated copy (`server/devices/catalog.json`); a test fails when the copy is out of date.

## What the hub's check means

Before a device can be switched on, its hub connects and listens. The report (`verificationFrom()` in `server/devices/service.js`) says, per check: passed, failed, a note, or **not checked**.

| Check | What is tested | What is not |
|---|---|---|
| Connection, sign-in | The hub reached the broker or device and was let in | |
| Encryption | Whether the link is encrypted | An unencrypted local link is a note, not a failure |
| Maker and model | **Not checked.** These protocols give no way to confirm what a device is | Two devices that answer the same way can't be told apart |
| Each reading | A value of the right type arrived within eight seconds | That the value is correct |
| Values fit | Messages that didn't fit the type or range were dropped and counted | |
| Changing things | **Not checked.** Nothing is written during the check | The first change a person approves is read back |

"Verified" means every expected reading was heard. "Partial" means the connection worked and some readings were not heard; a person can still switch it on, and that choice is recorded.

## The device profile format

A profile is one JSON object (format 1). Validation: `validateProfile()`.

| Field | Meaning |
|---|---|
| `id`, `version` | A reverse-domain id and an exact version. Your own profiles start with `user.` |
| `name`, `author`, `manufacturer`, `model`, `revisions` | Who and what |
| `category`, `domain` | What kind of device; `iot`, `industrial` or `embedded` |
| `protocol.adapter` | `mqtt`, `modbus-tcp`, `http`, or a protocol from the not-built list |
| `connection.instructions` | Plain sentences: how to connect the device |
| `connection.fields` | The settings a person enters (text, number, secret, toggle, choice) |
| `points` | What can be read or changed. Each: `id`, `name`, `kind` (sensor or actuator), `type` (boolean, number, enum, text), `unit`, `range`, `step`, `access` (read or read-write), `risk`, and a `binding` |
| `binding` | Used only by the hub. MQTT: a state topic (with an optional JSON field) and a command topic. Modbus: table, address, number format, scale. HTTP: a path and a JSON field; a command request |
| `availability` | MQTT: the topic on which the device says it is online or offline |
| `constraints` | Safety restrictions, in sentences. Required for locks, actuators, controllers and industrial equipment |
| `permissions`, `dependencies` | What the hub needs to reach it |
| `tests` | Level (unit, simulation, hardware-in-the-loop, physical), passed, total, evidence |
| `signature` | Ed25519 over the rest, by the publisher |

What a profile cannot do: make a number writable without a range; expose firmware, a reset, a password or pairing as a point; use a wildcard topic; claim hardware tests for a simulated device.

## Risk

| Risk | Which points | Effect |
|---|---|---|
| Low | A lamp, a plug, a fan | Follows the account's permission level |
| Elevated | Anything industrial; points a profile marks | Asks every time. An automation that changes one says so when you approve it |
| High | Locks, actuators, controllers | Asks every time. No automation may change it |

A profile can raise a point's risk; the device's category can raise it further; nothing lowers it.
