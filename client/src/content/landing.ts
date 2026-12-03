/**
 * The landing page's words: what HANNAH does, what's next and the FAQ.
 * The page, the search structured data and /llms.txt all read from here, so
 * they always say the same thing.
 */
export type IconName = "Radar" | "AudioLines" | "Bot" | "Brain" | "Cable" | "CalendarDays" | "Code2" | "Cpu" | "Ear" | "FolderKanban" | "HardDrive" | "ImagePlus" | "MonitorSmartphone" | "PackageOpen" | "Sparkles" | "Waypoints" | "Workflow";

/** Everything here ships in this release. Each line says what it really does. */
export const CAPABILITIES = [
  {
    icon: "ImagePlus",
    title: "Pictures and video clips",
    description: "Ask \u201Cdraw a red fox in snow\u201D or \u201Cmake a 5-second clip of waves\u201D and the result appears in the chat, through your own OpenAI, xAI or Together key. Your daily budget applies.",
  },
  {
    icon: "Code2",
    title: "Runs code for you",
    description: "Python and JavaScript run in a sandbox in your own browser, with no network access. HANNAH can work out sums and draw charts from your data, and any code block has a Run button.",
  },
  {
    icon: "FolderKanban",
    title: "Projects and shared links",
    description: "Group chats into projects with their own instructions. Share a chat as a read-only link that you can delete at any time.",
  },
  {
    icon: "Cpu",
    title: "Any model, your choice",
    description: "Groq, OpenAI, Anthropic, Gemini, OpenRouter, Mistral, DeepSeek, xAI and more, or models on your own hardware with Ollama, LM Studio, llama.cpp or vLLM.",
  },
  {
    icon: "Waypoints",
    title: "Picks the right model for you",
    description: "Auto mode chooses a model for each message by Balanced, Best quality, Budget, Fastest or Private rules, shows you why before you send, and falls back if a provider fails.",
  },
  {
    icon: "Bot",
    title: "A team of specialist agents",
    description: "Turn on Team and HANNAH plans the task, runs Research, Coding, Memory and Tasks agents in parallel, then checks the result before answering.",
  },
  {
    icon: "AudioLines",
    title: "Talk naturally",
    description: "Speak and listen in English, Hindi and Marathi. Use your device's voices or OpenAI voices, Whisper transcription, and interrupt HANNAH mid-sentence.",
  },
  {
    icon: "Brain",
    title: "Memory you own",
    description: "See, edit, export or delete everything HANNAH remembers. With an account, sync it through your own Postgres, Supabase, Neon or SQLite database.",
  },
  {
    icon: "HardDrive",
    title: "Local and offline",
    description: "Run a model in your browser with WebLLM, on your phone with llama.cpp, or on your server. Private mode guarantees nothing goes to a cloud AI provider.",
  },
  {
    icon: "Sparkles",
    title: "A companion with presence",
    description: "A real-time 3D avatar that smiles, listens, thinks and talks, reacting to the mood of each reply.",
  },
  {
    icon: "Workflow",
    title: "Visual workflow automation",
    description: "Connect triggers, AI steps, conditions and integrations on a canvas. Workflows run on HANNAH's server on a schedule or from a webhook, with retries, approvals and a record of every step.",
  },
  {
    icon: "Cable",
    title: "Build on it",
    description: "An OpenAI-compatible API, MCP server and client, agent-to-agent (A2A) messaging, signed webhooks and a JavaScript SDK.",
  },
  {
    icon: "PackageOpen",
    title: "Skills marketplace",
    description: "Add first-party agents and community instruction skills, checked for integrity and publisher signatures before install.",
  },
  {
    icon: "Waypoints",
    title: "Search and deep research",
    description: "Turn on Search the web and HANNAH searches, opens the pages and answers with citations you can click. Deep research plans the work and writes a report; every citation is checked against what was read, and pages it couldn't open are listed.",
  },
  {
    icon: "HardDrive",
    title: "PowerPoint, PDF, Word and Excel",
    description: "Ask for a deck, a report or a workbook in plain words, from your files or from research. Files are editable, Excel formulas are real formulas, and each file is opened again and checked before you get it.",
  },
  {
    icon: "Ear",
    title: "“Hey HANNAH”",
    description: "Turn on the wake word and start talking hands-free in the desktop app, on Android or in a browser tab. It's detected on your device; no audio leaves it until you speak to HANNAH.",
  },
  {
    icon: "CalendarDays",
    title: "Calendar and email",
    description: "Connect Google or Microsoft with their own sign-in. HANNAH reads your calendar and mail when you ask, and adds events, saves drafts or sends mail only after you approve.",
  },
  {
    icon: "MonitorSmartphone",
    title: "Your phone, from your computer",
    description: "Pair your phone, then ask from your computer to call or text someone. HANNAH finds them in the phone's contacts, and the phone's own dialer or Messages opens with it filled in. You tap Call or Send.",
  },
  {
    icon: "MonitorSmartphone",
    title: "Tasks across devices",
    description: "Sign in on each device and start a task on your laptop, follow it on your phone, and approve its next step from whichever device is in your hand.",
  },
  {
    icon: "Radar",
    title: "Robots, checked before they move (beta)",
    description: "Ask a robot to go somewhere, inspect a route or move an arm. A Safety Gateway checks every request, you approve it, and the result is verified from the robot's own state. Tested with HANNAH's built-in simulators; not yet run on a physical robot.",
  },
  {
    icon: "Cpu",
    title: "HANNAH OS, an AI-native operating system (beta)",
    description: "HANNAH as a Linux operating system in five editions, from a desktop to a robot's computer: ask your computer in plain words, approve the plan, and every step is checked by the system and verified. Tested in software and in CI; no image has been released to install yet.",
  },
] as const;

/**
 * The automation section. Every step named here is a node in the engine
 * (server/workflows/nodes.js); src/__tests__/LandingContent.test.ts checks
 * each integration's status against the registry, so the site can't promise
 * a step the engine doesn't have.
 */
export const AUTOMATION = {
  points: [
    ["A real visual editor", "Drag steps onto a canvas, connect them, and configure each one. Copy, paste, undo, tidy up, import and export; drafts and published versions."],
    ["Triggers", "Run by hand, on a schedule in your time zone, when a new email arrives in Gmail or Outlook, when you upload a file, from a webhook (secret token or HMAC signature with replay protection), or when something happens in HANNAH."],
    ["AI steps that do work", "Ask any model through HANNAH's gateway, extract structured fields from text, classify, or hand a task to a specialist agent with your memories."],
    ["Logic, data and code", "If, Switch, Filter, Merge, Split into items, Aggregate, Wait and Approval steps; set, map, parse, convert and validate data with safe {{ expressions }}; or write JavaScript that runs in an isolated sandbox with no network or file access."],
    ["Runs you can inspect", "Every run records each step's input, output, timing, attempts and exact error. Retry from the failed step, run again, cancel, or approve a waiting step from any device."],
    ["Built to keep going", "Durable queue, retries with backoff, step and workflow time limits, recovery after a server restart, and a dead-letter state instead of silent loss."],
    ["Safe by design", "Credentials are encrypted and never shown again, internal network addresses are blocked, and a workflow lists what it may do before you activate it."],
    ["Describe it instead", "Type “every morning, summarize my new email” and HANNAH drafts the workflow. It stays a draft until you test, publish and activate it."],
  ] as const,
  flow: ["Webhook", "Extract invoice", "AI review", "Over 1,000?", "Save invoice", "Notify me"] as const,
  integrations: [
    { type: "action.http", name: "Any HTTP API", status: "available" },
    { type: "trigger.webhook", name: "Webhooks", status: "available" },
    { type: "trigger.schedule", name: "Schedules (cron)", status: "available" },
    { type: "action.email", name: "Gmail and Outlook", status: "available" },
    { type: "action.calendar", name: "Google and Outlook Calendar", status: "available" },
    { type: "action.github", name: "GitHub", status: "available" },
    { type: "action.slack", name: "Slack", status: "available" },
    { type: "action.discord", name: "Discord", status: "available" },
    { type: "action.notion", name: "Notion", status: "available" },
    { type: "action.postgres", name: "PostgreSQL, Supabase, Neon", status: "beta" },
    { type: "ai.prompt", name: "23+ AI providers", status: "available" },
    { type: "ai.agent", name: "Specialist agents", status: "beta" },
    { type: "action.memory", name: "HANNAH memory", status: "available" },
    { type: "action.reminder", name: "HANNAH reminders", status: "available" },
    { type: "trigger.email", name: "New-email trigger", status: "available" },
    { type: "device.browser", name: "Read pages on your desktop", status: "beta" },
    { type: "device.coding", name: "Coding tasks on your desktop", status: "beta" },
    { type: "trigger.file", name: "File uploads (CSV, JSON, text)", status: "available" },
    { type: "data.code", name: "JavaScript in a sandbox", status: "beta" },
  ] as const,
} as const;

/** The model section: the providers HANNAH connects to (server/providers/catalog.js) and Auto's routing modes (services/ModelRouting.ts; LandingContent.test.ts keeps them in step). */
export const MODEL_PROVIDERS = {
  cloud: ["Groq", "OpenAI", "Azure OpenAI", "Amazon Bedrock", "Hugging Face", "Anthropic", "Google Gemini", "OpenRouter", "Together AI", "Cerebras", "DeepSeek", "Mistral AI", "xAI Grok", "Fireworks AI", "NVIDIA NIM", "SambaNova", "Perplexity", "Hyperbolic"],
  local: ["Ollama", "LM Studio", "llama.cpp", "vLLM / LiteLLM", "WebLLM in the browser", "On-device on Android and iOS"],
} as const;

export const ROUTING_MODES = [
  ["Balanced", "Fits the model to each message: light for chat, stronger for coding and research."],
  ["Best quality", "The most capable model you can use, for every message."],
  ["Budget", "The lowest-cost model that can still handle the message."],
  ["Fastest", "The quickest measured model, then models known to be fast."],
  ["Local only", "Only models running on the same machine as the HANNAH server (in the desktop app, this computer). Nothing leaves that machine, not even to your local network."],
  ["Private", "Only models on hardware you control: this machine, your local network or a server you declared. Nothing goes to a cloud AI provider."],
  ["Offline", "Only models on the HANNAH server's own machine, and nothing that needs the internet. For a model inside the app itself, pick the browser or on-device mode."],
  ["Custom", "Your own provider list and quality ceiling."],
] as const;

export type Status = "available" | "beta" | "upcoming";

/** The agent section. Statuses follow docs/PLATFORM_SUPPORT.md. */
export const AGENTS = {
  team: ["Research", "Coding", "Memory", "Tasks"],
  computer: [
    { name: "Files and terminal", text: "Share a folder in the desktop app; HANNAH reads it, edits read-write folders and runs commands such as your tests. Each write and command asks you in a system dialog.", status: "available" },
    { name: "Desktop tasks from workflows", text: "A server workflow can ask your desktop app to read a web page in a hidden, signed-out window or run a coding task in a shared folder. Each task asks you first.", status: "beta" },
    { name: "Computer use", text: "Seeing the screen and using the mouse and keyboard. Today only in a desktop app you build yourself with the bridge; coming to the downloadable app.", status: "upcoming" },
  ] as { name: string; text: string; status: Status }[],
} as const;

/** AI Workforce: teammates that work on the server (README, "AI Workforce"). Beta: needs a signed-in account. */
export const WORKFORCE = {
  status: "beta" as Status,
  parts: [
    ["Teammates with a role", "Start from 11 templates, such as Research Analyst, Software Engineer or Personal Assistant, or describe your own. Each has instructions, its own memory and an autonomy level you set."],
    ["Tasks that keep going", "Tasks run on the server, so they continue when HANNAH is closed. A teammate can plan, hand work to another and have a different one check the result."],
    ["A cloud computer", "Files, a sandboxed terminal and a real browser. Watch the browser live and take control at any time."],
    ["Skills and routines", "Teach a skill by showing it. Once you've tested and approved it, run it on a schedule, when something happens, or from a signed webhook."],
    ["A vault, not a prompt", "Credentials are encrypted and never shown to the model. A teammate uses one only on the sites you name, and only if you assign it."],
    ["You approve what matters", "Sending, publishing, deleting and changing access always ask first. Payments and robot motion aren't available to teammates at all."],
  ] as const,
} as const;

/**
 * What works where, from docs/PLATFORM_SUPPORT.md (simplified: “yes”, a short
 * note, or “—” for not available).
 */
export const PLATFORM_MATRIX = {
  columns: ["Web", "macOS, Windows, Linux", "Android", "iOS"],
  rows: [
    ["Chat, voice, agents and memory", "yes", "yes", "yes", "Build from source"],
    ["Local models", "WebLLM (WebGPU)", "WebLLM; Ollama via the server", "On-device", "On-device"],
    ["“Hey HANNAH” wake word", "Desktop browsers", "yes", "While on screen", "—"],
    ["Visual workflows", "yes", "yes", "Runs view; canvas best on larger screens", "Runs view; canvas best on larger screens"],
    ["Files, terminal and desktop workflow tasks", "—", "yes", "—", "—"],
    ["Call or text from your computer (Phone Bridge)", "Sends the request", "Sends the request", "yes", "Build from source"],
    ["Reminders when HANNAH is closed", "—", "While the app runs", "yes", "yes"],
    ["Automatic updates", "yes", "macOS, Windows, AppImage", "Web updates", "—"],
  ],
} as const;

/** Planned, not in this release. */
/**
 * The robotics section. Each capability named here is checked against the
 * server's contract by src/__tests__/LandingContent.test.ts, so the site can't
 * name one the robot runtime doesn't implement. The limits are part of the
 * content on purpose: this is tested with simulators only.
 */
export const ROBOTICS = {
  status: "beta" as Status,
  rules: [
    ["The AI never touches a motor", "A model can only pick a named capability, such as “drive to a place”. The robot's own planner and controller do the moving."],
    ["Checked twice, then approved by you", "A Safety Gateway on the server and another on the robot refuse a goal outside the workspace, a robot that isn't ready, or a speed above its limit, and say why. Then you approve."],
    ["Stopping is always allowed", "Stop, pause and cancel never wait for approval. If the robot loses its link to HANNAH, it stops by itself."],
    ["Verified, or not called done", "“Arrived” is said only when the robot's reported position matches the goal. A grasp counts only when the gripper reports it is holding the object."],
  ],
  capabilities: [
    { id: "navigate_to", label: "Drive to a named place" },
    { id: "return_to_dock", label: "Return to the dock" },
    { id: "inspect_area", label: "Visit points and report" },
    { id: "report_surroundings", label: "Say what the range sensor detects" },
    { id: "capture_image", label: "Take a picture, when you've switched the camera on" },
    { id: "move_robot_arm", label: "Move an arm" },
    { id: "grasp_object", label: "Grasp an object" },
    { id: "release_object", label: "Release it" },
    { id: "stop_motion", label: "Stop" },
  ],
  also: ["Plans: several steps under one approval that lists every step", "Fleet: HANNAH picks the nearest ready robot and says why", "Commissioning: a physical robot can't move until a person completes eleven checks", "Figures from real records: outcomes, durations, command latency", "HANNAH Robot OS: motor drivers for ODrive, Dynamixel and VESC behind the robot's own speed limits, a latched software stop shared by every service, and a Linux disk image with safe A/B updates"],
  limits: [
    "Tested with HANNAH's built-in simulators: a mobile robot and an arm.",
    "Motor drivers (ODrive, Dynamixel, VESC) are tested against each protocol's byte format and simulated connections, not on a real motor. CI builds the Robot OS disk image and boots it in QEMU to its READY check; it hasn't run on a robot's own computer, and no image has been released.",
    "The ROS 2 and Gazebo files are written and have not been run yet. No physical robot has been connected.",
    "HANNAH is not safety-certified, and Stop is a software request, not an emergency stop.",
  ],
} as const;

/**
 * The Devices section. The protocols named here are the ones the hub has an
 * adapter for (server/devices/profiles.js); a test fails if this list says
 * more than the server does, or if a shipped profile is called plug and play.
 */
export const DEVICES = {
  status: "beta" as Status,
  rules: [
    ["A hub on your own network", "A small program, HANNAH Edge, runs on a computer next to your devices. It speaks to them and opens the connection to HANNAH. Nothing connects in to your network."],
    ["Added without writing code", "Pick the device from a list, give HANNAH its manual, or describe it with a form. The hub then connects and shows you what it heard, before anything is switched on."],
    ["You choose what may be changed", "Reading is separate from changing. HANNAH can change only what you allowed, inside its range, and a change counts as done only when the device itself reports the new value."],
    ["Automations with no AI in them", "“When the temperature is above 28, switch the fan on” is approved once. After that the hub runs it by itself, and keeps running it without the internet."],
  ],
  protocols: [{ id: "mqtt", label: "MQTT" }, { id: "modbus-tcp", label: "Modbus TCP" }, { id: "http", label: "HTTP on the local network" }, { id: "opcua", label: "OPC UA (unencrypted endpoints)" }, { id: "matter", label: "Matter, through a Matter server" }, { id: "zwave", label: "Z-Wave, through Z-Wave JS" }, { id: "modbus-rtu", label: "Modbus over a serial line (RTU)" }, { id: "zigbee", label: "Zigbee, through Zigbee2MQTT" }, { id: "ble", label: "Bluetooth LE (Linux hubs)" }],
  notBuilt: [{ id: "coap", label: "CoAP" }, { id: "gpio", label: "GPIO, I2C and SPI on the hub's own board" }, { id: "usb", label: "Raw USB and serial device drivers" }],
  also: ["A manual's values come with the page and the line each was read from, and every one starts as unverified", "Each device shows how far its description was tested", "A value says whether it is live or only the last one known, and how old it is"],
  limits: [
    "Tested with HANNAH's own simulated devices, which speak MQTT and Modbus TCP over real sockets. No physical device has been connected.",
    "No description of a real product ships yet, and none is called plug and play.",
    "OPC UA works only with endpoints that allow anonymous, unencrypted access; signed or encrypted endpoints are refused, never downgraded.",
    "Matter and Z-Wave go through their own controller programs (python-matter-server, Z-Wave JS), which pair the devices. Both are tested only against simulated controllers and need checking with real radios.",
    "Zigbee goes through Zigbee2MQTT, which pairs the devices; Bluetooth LE works on Linux hubs through BlueZ; Modbus over a serial line runs on the hub's own serial port. All three are tested only against simulators and fakes and need checking with real hardware.",
    "CoAP, GPIO, I2C and SPI on the hub's own board, and raw USB or serial devices without a profile are not built.",
    "No HANNAH OS image has been released yet: the hub is a program you start on a computer you already have.",
    "HANNAH is not a safety system. A lock, a heater or a machine keeps its own protections.",
  ],
} as const;

/**
 * The HANNAH OS page. The operating modes and the command checks are the
 * server's own words (server/robotics/autonomy.js MODES, chain.js STEP_TITLE),
 * checked by src/__tests__/LandingContent.test.ts, and so are the limits:
 * nothing here has run on a physical robot or a booted image.
 */
export const HANNAH_OS = {
  status: "beta" as Status,
  editions: [
    {
      id: "desktop",
      title: "Desktop",
      for: "Your own computer",
      text: "GNOME on Ubuntu 26.04 with HANNAH built in: press Super+Space anywhere and ask, or right-click files and ask about them.",
      points: ["Ask your computer to do things: install an app, pair a Bluetooth device, switch networks, find what's using memory", "The This computer screen shows the plan, the risk of each step and what was checked; a notification tells you when it needs you or is done", "Apps from Ubuntu, Flatpak and snap, toolbox containers, and signed HANNAH skills in a sandbox that can't approve their own changes", "Offline voice and scheduled checks such as “check disk space every morning”"],
    },
    {
      id: "developer",
      title: "Developer",
      for: "Building with HANNAH",
      text: "The Desktop edition plus build tools, ROS 2 Lyrical, HANNAH's SDK and its robot and device simulators.",
      points: ["“Prepare this computer for ROS development” sets it up for you", "A normal terminal and every Linux tool are still there"],
    },
    {
      id: "robot",
      title: "Robot",
      for: "A robot's own computer",
      text: "HANNAH Robot OS: Ubuntu 26.04 with ROS 2 Lyrical, the motor controller, sensors, the onboard Safety Gateway and the runtime that takes missions you approved in HANNAH.",
      points: ["Motor drivers for ODrive, Dynamixel and VESC, always inside the robot's own speed limits", "A ROS 2 bridge: /cmd_vel goes through the onboard Safety Gateway, with a watchdog and a latched e-stop", "GPS, ultrasonic, depth, force/torque and pressure sensors; an obstacle too close stops or slows the robot", "Signed firmware and configuration updates, applied only while the robot is stopped", "An on-robot assistant that can only pick from the robot's approved missions", "For x86-64 and arm64 computers and the Raspberry Pi 4 and 5"],
    },
    {
      id: "iot",
      title: "IoT",
      for: "A small box next to your devices",
      text: "HANNAH Edge, the hub for lights, plugs, sensors, meters and machines over MQTT, Modbus (TCP and serial), HTTP, OPC UA, Matter, Z-Wave, Zigbee and Bluetooth LE, with a local MQTT broker. Approved automations keep running without the internet.",
      points: ["Headless and unattended", "Also planned as an Ubuntu Core 26 image"],
    },
    {
      id: "industrial",
      title: "Industrial",
      for: "A gateway on a plant network",
      text: "The IoT edition locked down: one network for the equipment, one route out, no Wi-Fi or Bluetooth, a read-only system.",
      points: ["Nothing on the plant network can be reached from the internet", "Not a safety system: machines keep their own protections"],
    },
  ],
  examples: [
    "Find which application is using the most RAM",
    "Is my computer overheating?",
    "Why did this service fail?",
    "Connect my Bluetooth headphones",
    "Install a development environment for Python",
    "Prepare this computer for ROS development",
    "Create a project folder and organize these files",
    "Start my approved robot mission",
    "Pair my Bluetooth speaker",
    "Check disk space every morning",
    "Lock my screen",
  ],
  request: [
    ["You ask", "With Super+Space, the This computer screen, chat or the hannah-os command."],
    ["HANNAH looks first", "Your own Intelligence Service inspects the system with read-only actions. A question like “is it overheating?” is answered here."],
    ["A plan you can read", "Every step is one of 83 allowlisted actions, with its risk. A model can only choose from that list."],
    ["You approve", "Nothing changes before you say yes to exactly the steps you saw."],
    ["Checked again, by the system", "A separate broker re-checks each step, and the system's own password dialog appears for anything that changes the computer for everyone."],
    ["Run, then verified", "No shell, no root for the AI. Each step is read back from the system before it counts as done, and recorded in an audit log."],
  ],
  risks: [
    ["Reads only", "Only reads the system's state."],
    ["Your files", "Changes only your own files or session."],
    ["System change", "Changes the system for everyone; needs an administrator's password."],
    ["Can't be undone", "Can lose data or can't be undone; needs an administrator's password every time."],
    ["Drives a device", "Drives a connected device; needs an administrator's password."],
    ["Robot motion", "Moves a robot or machine; only the robot's own safety chain may do this."],
  ],
  features: [
    ["Black box", "Records a robot's motors, sensors, navigation, AI decisions and system events on a timeline you can search and replay. “Why did my robot stop?” gets an answer that keeps confirmed facts apart from suspected causes and cites the evidence."],
    ["Safety and autonomy", "Six operating modes, a safety profile per robot (speed, area, keep-out zones, battery, time windows) and an autonomy policy set by the account or the team. No switch turns every check off."],
    ["Teleoperation and rescue", "Take manual control with the keyboard or a gamepad. Commands live 400 ms and need the deadman held, so the robot holds when input stops or the link drops, and autonomy comes back only after it is checked. It works from telemetry; there's no camera stream yet."],
    ["Simulation to real", "Test a mission in simulation, compare the simulated robot's setup with the real one, then deploy in stages: development robot, test robot, a few robots, then more. Passing in simulation never approves a physical run."],
    ["Works with other robots", "One set of capabilities across HANNAH's own robots and VDA 5050 fleets. A mission a robot can't do is refused with the reason, and vendor errors are put into the same terms."],
    ["Zero-trust security", "Every robot and device has its own identity, keys that rotate and can be revoked, mutual TLS where supported, and commands that expire and can't be replayed. Unregistered hardware is quarantined."],
    ["Hardware packages", "Drivers, adapters, maintenance rules and mission skills, each with its publisher, version, compatibility, permissions and a verified signature. A package is labelled developer-published or compatibility-tested, with what it was tested on."],
    ["Edge resources", "Real CPU, memory, GPU, temperature, storage and battery readings from the robot's computer, never estimates. Safety and navigation are never throttled, and HANNAH suggests a local model that fits."],
    ["Device graph", "How robots, machines, sensors, rooms, maps and workflows relate, with the history of each link. A question like “which robot watches the machine with this sensor?” is answered from live state."],
    ["Predictive maintenance", "Learns each component's normal range and flags drift, spikes and trends with the measurements behind them. A finding says whether it is a measured anomaly, a suspected cause or a confirmed fault, and never names a failure date."],
    ["Self-diagnostics and recovery", "Finds what is failing across the server, AI providers, robots and devices. Low-risk fixes run on their own and are checked; others wait for your approval. Stops, motors and power are never recovered automatically."],
    ["Traffic between robots", "Robots on the same map reserve the path segments and zones they are about to use. A conflicting robot waits its turn, a reservation ends when its time runs out or its robot goes offline, and a deadlock is broken by making one robot yield. It grants permission to proceed; it never drives a robot."],
    ["Robot packages", "Signed packages installed onto a robot as a command the robot checks again with its own keys, and a signed revocation list: a revoked publisher or package is refused at install and reported if already installed."],
    ["Updates and rollback", "OS, runtime, driver and configuration updates, signed and rolled out in stages, with a known-good version to roll back to. Flashing firmware is a separate step that needs the exact hardware and your explicit approval."],
  ],
  modes: [
    ["Manual", "Only an operator holding a teleoperation session drives it."],
    ["Assisted", "An operator drives, or sends single missions that are each approved."],
    ["Supervised Autonomy", "Missions from people, agents and workflows, each movement approved."],
    ["Mission Autonomy", "Missions and plans within the account's permissions and policy."],
    ["Maintenance", "No missions: sensors and slow jogging by an operator only."],
    ["Safety Stop", "Stopped through the robot's own stop mechanism. Only stopping and reading."],
  ],
  chain: ["Who is asking", "The account allows it", "The robot may be commanded", "A valid command for this robot", "The robot is ready", "The operating mode allows it", "Inside the safety limits and profile", "Approved as required", "Sent to the robot"],
  limits: [
    "Built and tested in software, on a Mac, on Linux in CI and with HANNAH's simulators. Nothing has run on a physical robot yet, and the system services haven't run as an installed system.",
    "CI builds the images for all five editions, and the Robot OS image boots in QEMU. The other editions haven't been built or booted to a passing check yet, and no image has been released, so there is no HANNAH OS image to install yet.",
    "Motor drivers are tested against each protocol's byte format and simulated connections, not on a real motor. The ROS 2 and DDS security setup has not been run.",
    "Secure Boot and production signing keys don't exist yet, and an Ubuntu Core 26 image needs a signed model from a brand account.",
    "HANNAH OS is not safety-certified. A robot's physical emergency stop stays separate and always comes first.",
  ],
} as const;

export const ROADMAP = [
  ["Real devices and more ways to reach them", "Today devices work with HANNAH's own simulated ones and simulated controllers across nine protocols. Next: the same checks against real products and real Matter, Z-Wave, Zigbee and Bluetooth radios, then released images that make an edge computer a hub from first boot."],
  ["Robots in Gazebo and on real hardware", "Today robots work with HANNAH's built-in simulators. Running the ROS 2 adapter with Nav2 in Gazebo comes first, then a supervised physical robot, then arms with MoveIt 2."],
  ["Computer use in the desktop app", "Seeing the screen and using the mouse and keyboard, with approval for each action. Today it needs a desktop app you build yourself (see the README)."],
  ["Signed store releases", "Notarized macOS, signed Windows, Google Play and TestFlight builds."],
  ["Sign in to more services", "One-click sign-in for Slack, GitHub and Notion in workflows (today they use tokens or webhook URLs), and instant email triggers instead of checking every few minutes."],
  ["Shared workspaces", "Workflows and credentials a team can share. Today each belongs to one account."],
] as const;

export const FAQS = [
  {
    q: "What is HANNAH OS?",
    a: "HANNAH OS is HANNAH as a Linux-based operating system, built on Ubuntu 26.04 LTS, in five editions: Desktop, Developer, Robot, IoT and Industrial. You ask your computer in plain words; HANNAH looks first, proposes a plan of allowlisted steps, and changes nothing until you approve. A separate system broker checks every step again, the system's own password dialog appears for system changes, and every step is verified and recorded. No AI gets a shell or administrator rights, and robot motion always goes through the robot's own safety chain. It is experimental: CI builds the images and boots the Robot OS image in QEMU, but no image has been released, the services haven't run as an installed system, no physical robot has been connected, and it is not safety-certified.",
  },
  {
    q: "Can HANNAH control my lights, plugs and sensors?",
    a: "With simulated devices, yes; with real ones it is untested. You run a hub (HANNAH Edge) on a computer on your network, add a device by picking it from a list, giving HANNAH its manual or describing it with a form, and the hub checks the connection before you switch it on. HANNAH speaks MQTT, Modbus (TCP and serial), HTTP, OPC UA (unencrypted endpoints) and Bluetooth LE (Linux hubs), and reaches Matter, Z-Wave and Zigbee devices through a Matter server, Z-Wave JS or Zigbee2MQTT. It has been tested only with its own simulated devices and controllers. HANNAH is not a safety system.",
  },
  {
    q: "Can HANNAH control a robot?",
    a: "In simulation, yes; on real hardware, not yet. You add a robot under Robots, start HANNAH's robot runtime, and ask it to drive to a place, inspect a route, take a picture or move an arm. Every request is checked by a Safety Gateway, approved by you, and verified from the robot's own state. This is tested with HANNAH's built-in simulators only: the ROS 2 and Gazebo files have not been run, no physical robot has been connected, and HANNAH is not safety-certified. Its Stop button is a software request, not an emergency stop.",
  },
  {
    q: "What is HANNAH?",
    a: "HANNAH is a personal AI companion: you talk or type, and it answers with voice, remembers what you ask it to, and gets work done with a team of AI agents, with a live 3D avatar. It runs in the browser, as a desktop app for macOS, Windows and Linux, and on Android.",
  },
  {
    q: "What do I need to start?",
    a: "A free Groq API key from console.groq.com is enough for the web app. Your key stays in this browser tab and goes only to Groq. Where a HANNAH server includes its own models for accounts, an email and a password are all you need; the page says so when that's the case. A server operator can also give you an access token.",
  },
  {
    q: "Is it free?",
    a: "HANNAH has no paid tiers. You pay your AI provider directly for what you use, and many providers, including Groq, have free tiers. Local models cost nothing per message.",
  },
  {
    q: "Does HANNAH work offline?",
    a: "Yes, with a local model: WebLLM in a WebGPU browser (one ~900 MB download, then cached), or a downloaded model in the Android and iOS apps.",
  },
  {
    q: "Can HANNAH do things on my computer?",
    a: "Yes, in the desktop app. Share a folder in Settings → Desktop access and HANNAH can read files there, change files in folders you mark read-write, and run commands such as your tests. Every write and every command waits for your yes in a system dialog, and the app enforces those limits itself, outside the AI model. Turn on “Run workflow tasks” and your server workflows can also ask it to read a web page or run a coding task (beta); each task asks you first. Seeing your screen and using the mouse (computer use) still needs a desktop app you build yourself; it's on the roadmap for the downloadable app.",
  },
  {
    q: "Where do workflows run?",
    a: "On HANNAH's server, so a schedule or a webhook runs even when your devices are off. They need an account on a server with its database set up; each workflow, its runs and its credentials belong to your account only. Without an account, the simpler routines on the Automations screen run on your device while HANNAH is open.",
  },
  {
    q: "Where does my data go?",
    a: "Chat history and memories stay on your device unless you sign in to an account, which syncs them through a database the operator chooses. Requests go only to the AI provider you pick, and in Private mode only to self-hosted models.",
  },
  {
    q: "Which platforms are supported?",
    a: "The web app works in modern browsers and installs as a PWA. There are desktop apps for macOS, Windows and Linux and an Android app. The iOS app builds from source but isn't distributed yet.",
  },
  {
    q: "Can I use ChatGPT, Claude or Gemini models with HANNAH?",
    a: "Yes. Connect your own key for OpenAI, Anthropic, Google Gemini, Groq, OpenRouter, Mistral, DeepSeek, xAI and other providers, or run models locally with Ollama, LM Studio, llama.cpp, vLLM or WebLLM. Auto mode can pick a model for each message.",
  },
  {
    q: "Can HANNAH search the web and make documents?",
    a: "Yes. With Search the web on, HANNAH searches, reads the pages and cites them; Deep research writes a full report with its sources and what it couldn't verify. Ask for a PowerPoint, PDF, Word document or Excel workbook and you get a real file to download, written from your attached files, from that research or from the conversation. Web search uses your Groq key unless the server has a search API key; on a free Groq plan, several searches in a row can hit its per-minute limit, and HANNAH says so when that happens.",
  },
  {
    q: "Can I talk to HANNAH hands-free?",
    a: "Yes. Turn on “Hey HANNAH” in Settings → Voice. The wake word is detected on your device in the desktop app, on Android and in desktop browsers, and no audio leaves the device until you speak to HANNAH.",
  },
  {
    q: "How do I get help or report a problem?",
    a: "Open an issue on GitHub with what you did and what happened; Settings → Diagnostics can export a report with keys and personal details removed. For a security problem, don't post the details publicly: open an issue asking for a private contact, and the maintainer will reach you.",
  },
  {
    q: "Is HANNAH open source?",
    a: "HANNAH's source code is public on GitHub under a source-available, non-commercial license: you can read, run and modify it for personal and non-commercial use.",
  },
];
