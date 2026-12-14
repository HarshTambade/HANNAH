# HANNAH's Windows control helper: UI Automation and SendInput.
#
# One request per process, the same protocol as the macOS and Linux helpers
# (client/native/macos-control/HannahControl.swift, client/native/linux-control):
#
#   powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File hannah_uia_control.ps1 <command>
#
# with a JSON object on stdin, answers one JSON object on stdout
# ({"ok": true, ...} or {"ok": false, "code": "...", "error": "..."}).
#
# It runs as a child of HANNAH's desktop app (electron/dist/control.mjs,
# createWindowsAdapter). The rules -- when HANNAH may act, what needs your
# approval, which apps are off limits -- live in the app; this helper only
# observes and acts as told, and refuses password fields itself.
#
# Everything it needs ships with Windows 10 and 11: Windows PowerShell 5.1, the
# .NET Framework's UI Automation client (System.Windows.Automation) and its C#
# compiler, which compiles the small C# part below. The tree walk is in
# C# too, not PowerShell: every UI Automation property is a call into the other
# app, and a compiled loop with a cache request keeps a 300-element observation
# to about a second.
#
# Compiling that C# takes a second or more on an older PC, so it happens once per
# version of it: the DLL is kept under %LOCALAPPDATA%\HANNAH\uia-helper, named by a
# SHA-256 of the source, the references and the .NET runtime version, and later
# requests load it instead of running the compiler (Import-HelperAssembly). Any
# trouble with that folder falls back to compiling in memory, as before. The
# folder is the user's own and no more writable than the per-user install folder
# this script runs from, so it doesn't change who can alter what runs.
#
# Semantic first: `observe` returns the focused window's UI Automation tree
# (control types, names, values, states, patterns, frames) with a path for each
# element (window index, then child indexes in the control view);
# `press`, `show-menu`, `focus`, `set-value`, `select-text`, `increment` and
# `decrement` act on an element by path through UI Automation patterns, after
# checking it's still the element that was observed (role and label).
# `click`, `scroll`, `drag`, `type` and `key` are real input events (SendInput),
# for when there's no element to act on. Coordinates are physical screen pixels:
# the helper makes itself per-monitor DPI aware, so the frames it reports and the
# points it clicks are in the same space.
#
# Windows has no per-app accessibility permission. What it does enforce: input
# can't reach an app running as administrator from HANNAH (not elevated), and
# nothing reaches the secure desktop (UAC prompts, the lock screen). The helper
# reports that instead of hiding it.
#
# Keep this file ASCII: Windows PowerShell reads scripts without a byte order
# mark in the system's ANSI code page. The C# must stay C# 5 (no $"..." strings,
# no ?., no nameof): that's the compiler the .NET Framework has.
#
# Status: unit-tested through a fake execFile (plugins/desktop-tools/control.test.mjs).
# Exercised on a real Windows desktop only by CI (client/scripts/windows-control-check.mjs
# on the windows-latest Electron job, with Notepad); never run on the owner's PCs.

param([Parameter(Position = 0)][string]$Command = '')

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'

# Organizations can lock PowerShell into Constrained Language Mode (WDAC, AppLocker), which forbids
# Add-Type. Say so plainly; HANNAH then reports that control isn't available here.
if ($ExecutionContext.SessionState.LanguageMode -ne 'FullLanguage') {
  $reason = "PowerShell on this computer runs in Constrained Language Mode (set by your organization), which doesn't allow HANNAH's UI Automation helper. HANNAH can't control apps here."
  if ($Command -eq 'status' -or $Command -eq 'request-access') {
    Write-Output (ConvertTo-Json -Compress @{ ok = $true; platform = 'win32'; accessibility = $false; reason = $reason })
    exit 0
  }
  Write-Output (ConvertTo-Json -Compress @{ ok = $false; code = 'ACCESSIBILITY_UNAVAILABLE'; error = $reason })
  exit 1
}

function Write-Answer([string]$Json) {
  # Anything outside printable ASCII as a \u escape, so the answer survives any console code page.
  $ascii = [regex]::Replace($Json, '[^\x20-\x7E]', { param($m) '\u{0:x4}' -f [int][char]$m.Value })
  [Console]::Out.Write($ascii + "`n")
  [Console]::Out.Flush()
}

if (-not $Command) {
  Write-Answer '{"ok":false,"code":"USAGE","error":"Usage: hannah_uia_control.ps1 <command> (JSON options on stdin)"}'
  exit 1
}

$source = @'
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Automation;
using System.Windows.Automation.Text;

public class HannahHelperError : Exception {
  public string Code;
  public HannahHelperError(string code, string message) : base(message) { Code = code; }
}

public static class HannahUiaHelper {
  // ----- Win32 -----

  [StructLayout(LayoutKind.Sequential)]
  public struct MOUSEINPUT { public int dx; public int dy; public uint mouseData; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
  [StructLayout(LayoutKind.Sequential)]
  public struct KEYBDINPUT { public ushort wVk; public ushort wScan; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
  [StructLayout(LayoutKind.Sequential)]
  public struct HARDWAREINPUT { public uint uMsg; public ushort wParamL; public ushort wParamH; }
  [StructLayout(LayoutKind.Explicit)]
  public struct InputUnion { [FieldOffset(0)] public MOUSEINPUT mi; [FieldOffset(0)] public KEYBDINPUT ki; [FieldOffset(0)] public HARDWAREINPUT hi; }
  [StructLayout(LayoutKind.Sequential)]
  public struct INPUT { public uint type; public InputUnion U; }

  [DllImport("user32.dll", SetLastError = true)] static extern uint SendInput(uint count, INPUT[] inputs, int size);
  [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);
  [DllImport("user32.dll")] static extern int GetSystemMetrics(int index);
  [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);
  [DllImport("user32.dll")] static extern bool BringWindowToTop(IntPtr window);
  [DllImport("user32.dll")] static extern bool AttachThreadInput(uint attach, uint attachTo, bool on);
  [DllImport("user32.dll")] static extern uint MapVirtualKey(uint code, uint mapType);
  [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr value);
  [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
  [DllImport("kernel32.dll")] static extern uint GetCurrentThreadId();

  const uint INPUT_MOUSE = 0, INPUT_KEYBOARD = 1;
  const uint MOUSE_MOVE = 0x0001, MOUSE_LEFTDOWN = 0x0002, MOUSE_LEFTUP = 0x0004, MOUSE_RIGHTDOWN = 0x0008, MOUSE_RIGHTUP = 0x0010;
  const uint MOUSE_WHEEL = 0x0800, MOUSE_HWHEEL = 0x1000, MOUSE_VIRTUALDESK = 0x4000, MOUSE_ABSOLUTE = 0x8000;
  const uint KEY_EXTENDED = 0x0001, KEY_UP = 0x0002, KEY_UNICODE = 0x0004;

  // ----- input and output -----

  public static bool LastOk;
  static Dictionary<string, object> input = new Dictionary<string, object>();
  static DateTime deadline = DateTime.UtcNow.AddSeconds(15);

  static HannahHelperError Fail(string code, string message) { return new HannahHelperError(code, message); }

  static double? Number(string key) {
    object value;
    if (!input.TryGetValue(key, out value) || value == null) return null;
    if (value is string || value is bool || value is IDictionary || value is object[]) return null;
    try { return Convert.ToDouble(value, CultureInfo.InvariantCulture); } catch (Exception) { return null; }
  }
  static string Text(string key) { object value; return input.TryGetValue(key, out value) ? value as string : null; }
  static int Integer(string key, int fallback) { double? value = Number(key); return value.HasValue ? (int)value.Value : fallback; }

  static string Clip(string value, int limit) {
    if (value == null) return null;
    string text = value.Replace("\0", "").Trim();
    if (text.Length == 0) return null;
    return text.Length > limit ? text.Substring(0, limit) + "\u2026" : text;
  }

  static void WriteString(StringBuilder json, string value) {
    json.Append('"');
    foreach (char c in value) {
      switch (c) {
        case '"': json.Append("\\\""); break;
        case '\\': json.Append("\\\\"); break;
        case '\n': json.Append("\\n"); break;
        case '\r': json.Append("\\r"); break;
        case '\t': json.Append("\\t"); break;
        default:
          if (c < 0x20 || c > 0x7E) json.Append("\\u").Append(((int)c).ToString("x4", CultureInfo.InvariantCulture));
          else json.Append(c);
          break;
      }
    }
    json.Append('"');
  }

  static void WriteJson(StringBuilder json, object value) {
    if (value == null) { json.Append("null"); return; }
    string text = value as string;
    if (text != null) { WriteString(json, text); return; }
    if (value is bool) { json.Append((bool)value ? "true" : "false"); return; }
    if (value is int || value is long || value is uint || value is short) { json.Append(Convert.ToInt64(value, CultureInfo.InvariantCulture).ToString(CultureInfo.InvariantCulture)); return; }
    if (value is double || value is float || value is decimal) {
      double number = Convert.ToDouble(value, CultureInfo.InvariantCulture);
      if (double.IsNaN(number) || double.IsInfinity(number)) json.Append("null");
      else json.Append(number.ToString("R", CultureInfo.InvariantCulture));
      return;
    }
    IDictionary map = value as IDictionary;
    if (map != null) {
      json.Append('{');
      bool first = true;
      foreach (DictionaryEntry entry in map) {
        if (!first) json.Append(',');
        first = false;
        WriteString(json, Convert.ToString(entry.Key, CultureInfo.InvariantCulture));
        json.Append(':');
        WriteJson(json, entry.Value);
      }
      json.Append('}');
      return;
    }
    IEnumerable list = value as IEnumerable;
    if (list != null) {
      json.Append('[');
      bool first = true;
      foreach (object item in list) {
        if (!first) json.Append(',');
        first = false;
        WriteJson(json, item);
      }
      json.Append(']');
      return;
    }
    WriteString(json, Convert.ToString(value, CultureInfo.InvariantCulture));
  }

  static Dictionary<string, object> Failure(string code, string message) {
    Dictionary<string, object> answer = new Dictionary<string, object>();
    answer["ok"] = false;
    answer["code"] = code;
    answer["error"] = message;
    return answer;
  }

  /** One request: the command and its JSON options in, one JSON answer out (never throws). */
  public static string Run(string command, string raw) {
    Dictionary<string, object> answer;
    try {
      input = new Dictionary<string, object>();
      if (raw != null && raw.Trim().Length > 0) {
        object parsed = null;
        try { parsed = new JavaScriptSerializer().DeserializeObject(raw); } catch (Exception) { parsed = null; }
        Dictionary<string, object> options = parsed as Dictionary<string, object>;
        if (options == null) throw Fail("BAD_INPUT", "The options aren't a JSON object.");
        input = options;
      }
      // The app kills the helper at 20 s; answer before that.
      deadline = DateTime.UtcNow.AddMilliseconds(Math.Max(1000, Math.Min(Integer("timeoutMs", 15000), 16000)));
      DpiAware();
      Dictionary<string, object> result = Dispatch(command);
      answer = new Dictionary<string, object>();
      answer["ok"] = true;
      foreach (KeyValuePair<string, object> pair in result) answer[pair.Key] = pair.Value;
    } catch (HannahHelperError error) {
      answer = Failure(error.Code, error.Message);
    } catch (ElementNotAvailableException) {
      answer = Failure("CHANGED", "The interface changed: that element went away. Look again before acting.");
    } catch (Exception error) {
      answer = Failure("INTERNAL", "The UI Automation call failed: " + error.Message);
    }
    LastOk = answer["ok"] is bool && (bool)answer["ok"];
    StringBuilder json = new StringBuilder();
    WriteJson(json, answer);
    return json.ToString();
  }

  static Dictionary<string, object> Dispatch(string command) {
    switch (command) {
      case "status": return Status();
      case "request-access": {
        // Windows has no per-app accessibility permission to ask for: report what's there.
        Dictionary<string, object> status = Status();
        Dictionary<string, object> result = new Dictionary<string, object>();
        result["accessibility"] = status["accessibility"];
        return result;
      }
      case "running": return Running();
      case "frontmost":
      case "observe": return Look(command);
      case "press":
      case "show-menu":
      case "focus":
      case "set-value":
      case "select-text":
      case "increment":
      case "decrement": return ActOnElement(command);
      case "click": return Click();
      case "drag": return Drag();
      case "scroll": return Scroll();
      case "type": return TypeText();
      case "key": return Key();
      case "activate": return Activate();
      case "quit": return Quit();
      case "window": return WindowCommand();
      default: throw Fail("USAGE", "Unknown command: " + command);
    }
  }

  /** Physical pixels everywhere: UI Automation frames and SendInput points in the same space. */
  static void DpiAware() {
    try { if (SetProcessDpiAwarenessContext(new IntPtr(-4))) return; } catch (Exception) { }
    try { SetProcessDPIAware(); } catch (Exception) { }
  }

  // ----- UI Automation helpers -----

  static object Prop(AutomationElement element, AutomationProperty property, bool cached) {
    try {
      object value = cached ? element.GetCachedPropertyValue(property, true) : element.GetCurrentPropertyValue(property, true);
      return value == AutomationElement.NotSupported ? null : value;
    } catch (InvalidOperationException) { return null; } // not cached, or the element went away (ElementNotAvailableException is one)
    catch (COMException) { return null; }
  }
  static bool Flag(AutomationElement element, AutomationProperty property, bool cached) {
    object value = Prop(element, property, cached);
    return value is bool && (bool)value;
  }
  static string Str(AutomationElement element, AutomationProperty property, bool cached) { return Prop(element, property, cached) as string; }

  static string RoleOf(AutomationElement element, bool cached) {
    ControlType type = Prop(element, AutomationElement.ControlTypeProperty, cached) as ControlType;
    if (type == null) return "";
    string name = type.ProgrammaticName ?? "";
    int dot = name.LastIndexOf('.');
    return dot >= 0 ? name.Substring(dot + 1) : name;
  }

  /** What a person would call it. A password field's name is its label, never its contents. */
  static string LabelOf(AutomationElement element, bool cached) {
    string name = Clip(Str(element, AutomationElement.NameProperty, cached), 200);
    if (name != null) return name;
    AutomationElement labelledBy = Prop(element, AutomationElement.LabeledByProperty, cached) as AutomationElement;
    if (labelledBy != null) {
      try { string label = Clip(labelledBy.Current.Name, 200); if (label != null) return label; } catch (Exception) { }
    }
    return Clip(Str(element, AutomationElement.HelpTextProperty, cached), 200);
  }

  static Dictionary<string, object> RectObject(System.Windows.Rect rect) {
    if (rect.IsEmpty || double.IsInfinity(rect.X) || double.IsNaN(rect.X) || rect.Width <= 0 || rect.Height <= 0) return null;
    Dictionary<string, object> frame = new Dictionary<string, object>();
    frame["x"] = (int)Math.Round(rect.X);
    frame["y"] = (int)Math.Round(rect.Y);
    frame["width"] = (int)Math.Round(rect.Width);
    frame["height"] = (int)Math.Round(rect.Height);
    return frame;
  }
  static Dictionary<string, object> FrameOf(AutomationElement element, bool cached) {
    object value = Prop(element, AutomationElement.BoundingRectangleProperty, cached);
    return value is System.Windows.Rect ? RectObject((System.Windows.Rect)value) : null;
  }

  static bool TryPattern<T>(AutomationElement element, AutomationPattern pattern, out T found) where T : class {
    found = null;
    object value;
    try { if (element.TryGetCurrentPattern(pattern, out value)) found = value as T; } catch (Exception) { found = null; }
    return found != null;
  }

  /** The text a field or document shows. Never a password field's. */
  static string ValueOf(AutomationElement element, string role, bool cached, int limit) {
    if (Flag(element, AutomationElement.IsPasswordProperty, cached)) return null;
    if (Flag(element, AutomationElement.IsValuePatternAvailableProperty, cached)) {
      string value = Str(element, ValuePattern.ValueProperty, cached);
      if (value != null) return Clip(value, limit);
    }
    object range = Prop(element, RangeValuePattern.ValueProperty, cached);
    if (range is double) return ((double)range).ToString("G", CultureInfo.InvariantCulture);
    if ((role == "Document" || role == "Edit") && Flag(element, AutomationElement.IsTextPatternAvailableProperty, cached)) {
      TextPattern text;
      if (TryPattern(element, TextPattern.Pattern, out text)) {
        try { return Clip(text.DocumentRange.GetText(limit + 1), limit); } catch (Exception) { return null; }
      }
    }
    return null;
  }

  static List<string> ActionsOf(AutomationElement element, bool cached) {
    List<string> actions = new List<string>();
    if (Flag(element, AutomationElement.IsInvokePatternAvailableProperty, cached)) actions.Add("Invoke");
    if (Flag(element, AutomationElement.IsTogglePatternAvailableProperty, cached)) actions.Add("Toggle");
    if (Flag(element, AutomationElement.IsExpandCollapsePatternAvailableProperty, cached)) actions.Add("ExpandCollapse");
    if (Flag(element, AutomationElement.IsSelectionItemPatternAvailableProperty, cached)) actions.Add("SelectionItem");
    if (Flag(element, AutomationElement.IsValuePatternAvailableProperty, cached) && !Flag(element, ValuePattern.IsReadOnlyProperty, cached)) actions.Add("Value");
    if (Flag(element, AutomationElement.IsRangeValuePatternAvailableProperty, cached)) actions.Add("RangeValue");
    return actions;
  }

  static CacheRequest ElementCache() {
    CacheRequest request = new CacheRequest();
    request.TreeFilter = Automation.ControlViewCondition;
    AutomationProperty[] properties = {
      AutomationElement.NameProperty, AutomationElement.ControlTypeProperty, AutomationElement.IsEnabledProperty,
      AutomationElement.HasKeyboardFocusProperty, AutomationElement.IsPasswordProperty, AutomationElement.BoundingRectangleProperty,
      AutomationElement.IsOffscreenProperty, AutomationElement.HelpTextProperty, AutomationElement.LabeledByProperty,
      AutomationElement.ProcessIdProperty, AutomationElement.NativeWindowHandleProperty,
      AutomationElement.IsInvokePatternAvailableProperty, AutomationElement.IsTogglePatternAvailableProperty,
      AutomationElement.IsExpandCollapsePatternAvailableProperty, AutomationElement.IsSelectionItemPatternAvailableProperty,
      AutomationElement.IsValuePatternAvailableProperty, AutomationElement.IsRangeValuePatternAvailableProperty,
      AutomationElement.IsTextPatternAvailableProperty,
      ValuePattern.ValueProperty, ValuePattern.IsReadOnlyProperty, TogglePattern.ToggleStateProperty,
      SelectionItemPattern.IsSelectedProperty, RangeValuePattern.ValueProperty,
    };
    foreach (AutomationProperty property in properties) request.Add(property);
    return request;
  }

  static List<AutomationElement> Children(AutomationElement parent, CacheRequest request) {
    List<AutomationElement> kids = new List<AutomationElement>();
    TreeWalker walker = TreeWalker.ControlViewWalker;
    try {
      AutomationElement child = request != null ? walker.GetFirstChild(parent, request) : walker.GetFirstChild(parent);
      while (child != null) {
        kids.Add(child);
        if (kids.Count > 5000) break;
        child = request != null ? walker.GetNextSibling(child, request) : walker.GetNextSibling(child);
      }
    } catch (ElementNotAvailableException) { }
    return kids;
  }

  // ----- apps and windows -----

  class TopWindow { public AutomationElement Element; public int Pid; public long Handle; }

  static bool IsFrameHost(int pid) {
    try { using (Process process = Process.GetProcessById(pid)) return string.Equals(process.ProcessName, "ApplicationFrameHost", StringComparison.OrdinalIgnoreCase); }
    catch (Exception) { return false; }
  }

  /** Store apps (Settings, Calculator) draw inside ApplicationFrameHost's window: the app is the process inside it. */
  static int HostedPid(AutomationElement frame, int framePid) {
    CacheRequest request = new CacheRequest();
    request.Add(AutomationElement.ProcessIdProperty);
    foreach (AutomationElement child in Children(frame, request)) {
      object pid = Prop(child, AutomationElement.ProcessIdProperty, true);
      if (pid is int && (int)pid != framePid && (int)pid > 0) return (int)pid;
    }
    return 0;
  }

  /** Top-level windows, each with the app it belongs to. */
  static List<TopWindow> RootWindows() {
    CacheRequest request = new CacheRequest();
    request.Add(AutomationElement.ProcessIdProperty);
    request.Add(AutomationElement.NativeWindowHandleProperty);
    request.Add(AutomationElement.NameProperty);
    Dictionary<int, bool> frameHost = new Dictionary<int, bool>();
    List<TopWindow> windows = new List<TopWindow>();
    foreach (AutomationElement element in Children(AutomationElement.RootElement, request)) {
      object pid = Prop(element, AutomationElement.ProcessIdProperty, true);
      object handle = Prop(element, AutomationElement.NativeWindowHandleProperty, true);
      if (!(pid is int)) continue;
      int owner = (int)pid;
      bool hosted;
      if (!frameHost.TryGetValue(owner, out hosted)) { hosted = IsFrameHost(owner); frameHost[owner] = hosted; }
      if (hosted) owner = HostedPid(element, owner);
      if (owner <= 0) continue;
      TopWindow window = new TopWindow();
      window.Element = element;
      window.Pid = owner;
      window.Handle = handle is int ? (int)handle : 0;
      windows.Add(window);
    }
    return windows;
  }

  /** An app's windows, ordered by window handle: indexes stay put when another window comes to the front. */
  static List<TopWindow> AppWindows(int pid) {
    List<TopWindow> windows = new List<TopWindow>();
    foreach (TopWindow window in RootWindows()) if (window.Pid == pid) windows.Add(window);
    windows.Sort(delegate (TopWindow a, TopWindow b) { return a.Handle.CompareTo(b.Handle); });
    return windows;
  }

  static int ForegroundPid() {
    IntPtr foreground = GetForegroundWindow();
    if (foreground == IntPtr.Zero) return 0;
    uint pid;
    GetWindowThreadProcessId(foreground, out pid);
    if (IsFrameHost((int)pid)) {
      try { int hosted = HostedPid(AutomationElement.FromHandle(foreground), (int)pid); if (hosted > 0) return hosted; } catch (Exception) { }
    }
    return (int)pid;
  }

  static Dictionary<int, string[]> processNames = new Dictionary<int, string[]>();
  /** The app's name (its file description, such as "Registry Editor") and its process name ("regedit"). */
  static string[] NamesOf(int pid) {
    string[] names;
    if (processNames.TryGetValue(pid, out names)) return names;
    string processName = "";
    string description = null;
    try {
      using (Process process = Process.GetProcessById(pid)) {
        processName = process.ProcessName;
        // Apps running as administrator don't let HANNAH read their file details; the process name stays.
        try { description = Clip(process.MainModule.FileVersionInfo.FileDescription, 200); } catch (Exception) { description = null; }
      }
    } catch (Exception) { }
    names = new string[] { description ?? processName, processName };
    processNames[pid] = names;
    return names;
  }

  static Dictionary<string, object> AppObject(int pid, int foregroundPid) {
    string[] names = NamesOf(pid);
    Dictionary<string, object> app = new Dictionary<string, object>();
    app["name"] = names[0];
    app["bundleId"] = names[1];
    app["pid"] = pid;
    app["active"] = pid == foregroundPid;
    app["hidden"] = false;
    return app;
  }

  static WindowVisualState VisualState(AutomationElement window) {
    WindowPattern pattern;
    if (TryPattern(window, WindowPattern.Pattern, out pattern)) {
      try { return pattern.Current.WindowVisualState; } catch (Exception) { }
    }
    return WindowVisualState.Normal;
  }

  static Dictionary<string, object> WindowObject(TopWindow window, int index, IntPtr foreground) {
    Dictionary<string, object> result = new Dictionary<string, object>();
    string title = null;
    try { title = Clip(window.Element.Current.Name, 300); } catch (Exception) { }
    WindowVisualState state = VisualState(window.Element);
    bool active = foreground != IntPtr.Zero && foreground.ToInt64() == window.Handle;
    result["index"] = index;
    result["title"] = title ?? "";
    result["role"] = "Window";
    result["minimized"] = state == WindowVisualState.Minimized;
    if (state == WindowVisualState.Maximized) result["maximized"] = true;
    result["main"] = active;
    result["active"] = active;
    if (state != WindowVisualState.Minimized) {
      Dictionary<string, object> frame = FrameOf(window.Element, false);
      if (frame != null) result["frame"] = frame;
    }
    return result;
  }

  static int TargetPid() {
    double? pid = Number("pid");
    if (pid.HasValue) {
      try { using (Process.GetProcessById((int)pid.Value)) { } }
      catch (ArgumentException) { throw Fail("APP_GONE", "That app isn't running any more."); }
      return (int)pid.Value;
    }
    int foreground = ForegroundPid();
    if (foreground <= 0) throw Fail("NO_APP", "No app is in front (the desktop may be locked or not interactive).");
    return foreground;
  }

  static int FocusedIndex(List<TopWindow> windows, IntPtr foreground) {
    for (int index = 0; index < windows.Count; index++) if (foreground != IntPtr.Zero && windows[index].Handle == foreground.ToInt64()) return index;
    for (int index = 0; index < windows.Count; index++) if (VisualState(windows[index].Element) != WindowVisualState.Minimized) return index;
    return windows.Count > 0 ? 0 : -1;
  }

  static Dictionary<string, object> Status() {
    Dictionary<string, object> result = new Dictionary<string, object>();
    result["platform"] = "win32";
    result["input"] = true;
    result["screenRecording"] = null;
    try {
      AutomationElement root = AutomationElement.RootElement;
      result["accessibility"] = root != null;
    } catch (Exception error) {
      result["accessibility"] = false;
      result["reason"] = "Windows UI Automation isn't answering, so HANNAH can't read app windows (" + error.Message + ").";
      return result;
    }
    IntPtr foreground = GetForegroundWindow();
    result["interactive"] = foreground != IntPtr.Zero;
    int pid = ForegroundPid();
    result["frontmost"] = pid > 0 ? (object)AppObject(pid, pid) : null;
    return result;
  }

  static Dictionary<string, object> Running() {
    int foreground = ForegroundPid();
    List<object> apps = new List<object>();
    Dictionary<int, bool> seen = new Dictionary<int, bool>();
    foreach (TopWindow window in RootWindows()) {
      if (seen.ContainsKey(window.Pid)) continue;
      seen[window.Pid] = true;
      apps.Add(AppObject(window.Pid, foreground));
    }
    Dictionary<string, object> result = new Dictionary<string, object>();
    result["apps"] = apps;
    return result;
  }

  // ----- observing -----

  static readonly Regex ERROR_WORDS = new Regex("\\b(error|errors|failed|failure|exception|fatal|cannot|can't|couldn't|unable|denied|invalid|not found|warning)\\b", RegexOptions.IgnoreCase);
  static readonly string[] INPUT_ROLES = { "Edit", "Document", "ComboBox", "CheckBox", "RadioButton", "Slider", "Spinner" };
  static readonly string[] TEXT_ROLES = { "Text", "Document", "Edit", "DataItem", "Header" };
  static readonly string[] INTERESTING_ROLES = { "Window", "Table", "DataGrid", "Document", "Header" };

  /** FNV-1a 64, the same as the macOS and Linux helpers'. */
  static string Fingerprint(List<string> parts) {
    ulong hash = 0xcbf29ce484222325UL;
    foreach (string part in parts) {
      foreach (byte b in Encoding.UTF8.GetBytes(part)) { hash ^= b; hash = unchecked(hash * 0x100000001b3UL); }
      hash ^= 0x1f;
      hash = unchecked(hash * 0x100000001b3UL);
    }
    return hash.ToString("x", CultureInfo.InvariantCulture);
  }

  class Pending { public AutomationElement Element; public string Path; public int Depth; }

  static Dictionary<string, object> Look(string command) {
    int pid = TargetPid();
    IntPtr foreground = GetForegroundWindow();
    int foregroundPid = ForegroundPid();
    List<TopWindow> windows = AppWindows(pid);
    int index = FocusedIndex(windows, foreground);
    Dictionary<string, object> result = new Dictionary<string, object>();
    result["app"] = AppObject(pid, foregroundPid);
    List<object> listed = new List<object>();
    for (int position = 0; position < windows.Count; position++) listed.Add(WindowObject(windows[position], position, foreground));
    result["windows"] = listed;
    if (index >= 0) result["window"] = WindowObject(windows[index], index, foreground);
    try {
      AutomationElement focused = AutomationElement.FocusedElement;
      if (focused != null && focused.Current.ProcessId == pid) {
        Dictionary<string, object> info = new Dictionary<string, object>();
        info["role"] = RoleOf(focused, false);
        string label = LabelOf(focused, false);
        if (label != null) info["label"] = label;
        if (Flag(focused, AutomationElement.IsPasswordProperty, false)) info["secure"] = true;
        result["focused"] = info;
      }
    } catch (Exception) { }
    if (command == "observe" && index >= 0) ObserveWindow(windows[index].Element, index, result);
    return result;
  }

  static void ObserveWindow(AutomationElement window, int windowIndex, Dictionary<string, object> result) {
    int maxNodes = Math.Max(20, Math.Min(Integer("maxNodes", 300), 800));
    int maxDepth = Math.Max(3, Math.Min(Integer("maxDepth", 30), 60));
    CacheRequest request = ElementCache();
    List<object> nodes = new List<object>();
    List<string> parts = new List<string>();
    List<string> lines = new List<string>();
    List<object> dialogs = new List<object>();
    List<object> errors = new List<object>();
    bool truncated = false;
    int visited = 0;
    Stack<Pending> stack = new Stack<Pending>();
    Pending start = new Pending();
    start.Element = window;
    start.Path = windowIndex.ToString(CultureInfo.InvariantCulture);
    start.Depth = 0;
    stack.Push(start);
    while (stack.Count > 0) {
      Pending item = stack.Pop();
      visited += 1;
      if (visited > maxNodes * 6 || nodes.Count >= maxNodes || DateTime.UtcNow > deadline) { truncated = true; break; }
      AutomationElement element = item.Element;
      bool cached = item.Depth > 0;
      bool secure = Flag(element, AutomationElement.IsPasswordProperty, cached);
      if (item.Depth > 0) {
        string role = RoleOf(element, true);
        bool isText = Array.IndexOf(TEXT_ROLES, role) >= 0;
        string name = LabelOf(element, true);
        string value = ValueOf(element, role, true, isText ? 600 : 200);
        List<string> actions = ActionsOf(element, true);
        Dictionary<string, object> frame = FrameOf(element, true);
        bool showing = frame != null && !Flag(element, AutomationElement.IsOffscreenProperty, true);
        bool enabled = Flag(element, AutomationElement.IsEnabledProperty, true);
        bool interesting = showing && (actions.Count > 0 || Array.IndexOf(INPUT_ROLES, role) >= 0 || name != null || value != null || Array.IndexOf(INTERESTING_ROLES, role) >= 0);
        if (interesting) {
          Dictionary<string, object> node = new Dictionary<string, object>();
          node["path"] = item.Path;
          node["role"] = role;
          if (name != null) node["label"] = name;
          if (value != null) node["value"] = value;
          string help = Clip(Str(element, AutomationElement.HelpTextProperty, true), 200);
          if (help != null && help != name) node["description"] = help;
          if (secure) node["secure"] = true;
          if (actions.Count > 0) node["actions"] = actions;
          if (!enabled) node["enabled"] = false;
          if (Flag(element, AutomationElement.HasKeyboardFocusProperty, true)) node["focused"] = true;
          object toggle = Prop(element, TogglePattern.ToggleStateProperty, true);
          if (Flag(element, SelectionItemPattern.IsSelectedProperty, true) || (toggle is ToggleState && (ToggleState)toggle == ToggleState.On)) node["selected"] = true;
          node["frame"] = frame;
          nodes.Add(node);
          parts.Add(item.Path + "|" + role + "|" + (name ?? "") + "|" + (value ?? "") + "|" + enabled);
          if (role == "Window") dialogs.Add(name ?? role);
          foreach (string candidate in new string[] { name, value }) {
            if (candidate == null) continue;
            if (isText) lines.Add(candidate);
            if (errors.Count < 20 && ERROR_WORDS.IsMatch(candidate)) errors.Add(candidate.Length > 300 ? candidate.Substring(0, 300) : candidate);
          }
        }
      }
      if (item.Depth < maxDepth && !secure) {
        List<AutomationElement> kids = Children(element, request);
        for (int position = kids.Count - 1; position >= 0; position--) {
          Pending child = new Pending();
          child.Element = kids[position];
          child.Path = item.Path + "." + position.ToString(CultureInfo.InvariantCulture);
          child.Depth = item.Depth + 1;
          stack.Push(child);
        }
      }
    }
    StringBuilder text = new StringBuilder();
    foreach (string line in lines) {
      if (text.Length + line.Length > 8000) break;
      text.Append(line).Append('\n');
    }
    result["elements"] = nodes;
    result["text"] = text.ToString();
    result["dialogs"] = dialogs;
    result["errors"] = errors;
    if (truncated) result["truncated"] = true;
    StringBuilder windowJson = new StringBuilder();
    WriteJson(windowJson, result.ContainsKey("window") ? result["window"] : null);
    parts.Add(windowJson.ToString());
    result["fingerprint"] = Fingerprint(parts);
  }

  // ----- acting on an element -----

  static AutomationElement Resolve(int pid, string pathText) {
    string[] pieces = pathText.Split('.');
    List<int> indexes = new List<int>();
    foreach (string piece in pieces) {
      int value;
      if (!int.TryParse(piece, NumberStyles.None, CultureInfo.InvariantCulture, out value)) throw Fail("BAD_INPUT", "An element path looks like 0.3.1.");
      indexes.Add(value);
    }
    if (indexes.Count == 0) throw Fail("BAD_INPUT", "An element path looks like 0.3.1.");
    List<TopWindow> windows = AppWindows(pid);
    if (indexes[0] < 0 || indexes[0] >= windows.Count) throw Fail("CHANGED", "That window isn't there any more. Look at the screen again.");
    AutomationElement element = windows[indexes[0]].Element;
    CheckWindowTitle(element);
    for (int depth = 1; depth < indexes.Count; depth++) {
      List<AutomationElement> kids = Children(element, null);
      if (indexes[depth] < 0 || indexes[depth] >= kids.Count) throw Fail("CHANGED", "The interface changed: that element isn't there any more. Look again before acting.");
      element = kids[indexes[depth]];
    }
    return element;
  }

  /** The app sends the observed window's title: a window that took its index (one opened or closed since) isn't it. */
  static void CheckWindowTitle(AutomationElement window) {
    string expected = Text("expectWindow");
    if (expected == null) return;
    string title = "";
    try { title = Clip(window.Current.Name, 300) ?? ""; } catch (Exception) { }
    if (title != expected) throw Fail("CHANGED", "The window HANNAH observed isn't the one there now (\"" + title + "\"). Look again before acting.");
  }

  /**
   * Input goes to whatever is in front. The app checked that before starting this helper, but starting
   * it takes a second or two: check again here, right before sending anything.
   */
  static void RequireForeground() {
    double? pid = Number("pid");
    if (!pid.HasValue) return;
    int front = ForegroundPid();
    if (front != (int)pid.Value) throw Fail("CHANGED", "Another app is in front now, not the one HANNAH observed. Look again before acting.");
    if (Text("expectWindow") == null) return;
    List<TopWindow> windows = AppWindows(front);
    int index = FocusedIndex(windows, GetForegroundWindow());
    if (index < 0) throw Fail("CHANGED", "The window HANNAH observed isn't in front any more. Look again before acting.");
    CheckWindowTitle(windows[index].Element);
  }

  static void CheckExpected(AutomationElement element) {
    object expectValue;
    IDictionary expected = input.TryGetValue("expect", out expectValue) ? expectValue as IDictionary : null;
    if (expected == null) throw Fail("BAD_INPUT", "Say which element you expect (role and label), so HANNAH doesn't act on the wrong one.");
    string role = RoleOf(element, false);
    string wantedRole = expected.Contains("role") ? expected["role"] as string : null;
    if (wantedRole != null && wantedRole != role) throw Fail("CHANGED", "The interface changed: expected a " + wantedRole + " but found a " + (role.Length > 0 ? role : "different element") + ". Look again before acting.");
    string found = LabelOf(element, false) ?? "";
    string wantedLabel = expected.Contains("label") ? expected["label"] as string : null;
    if (!string.IsNullOrEmpty(wantedLabel) && wantedLabel != found) throw Fail("CHANGED", "The interface changed: expected \"" + wantedLabel + "\" but found \"" + found + "\". Look again before acting.");
    if (!Flag(element, AutomationElement.IsEnabledProperty, false)) throw Fail("DISABLED", "That element is disabled right now.");
  }

  /** Invoke can wait for as long as a dialog it opened stays open: don't let that hang HANNAH. */
  static string InvokeWithTimeout(InvokePattern pattern) {
    Task task = Task.Factory.StartNew(new Action(delegate () { pattern.Invoke(); }));
    try {
      if (!task.Wait(3000)) return "Invoke (the app is still handling it; it may be showing a dialog)";
    } catch (AggregateException error) {
      Exception inner = error.InnerException ?? error;
      if (inner is ElementNotAvailableException) throw Fail("CHANGED", "The interface changed: that element went away. Look again before acting.");
      throw Fail("ACTION_FAILED", "The app refused to press it (" + inner.Message + ").");
    }
    return "Invoke";
  }

  static Dictionary<string, object> ActOnElement(string command) {
    int pid = TargetPid();
    string pathText = Text("path");
    if (string.IsNullOrEmpty(pathText)) throw Fail("BAD_INPUT", "Give the element's path from the last observation.");
    AutomationElement element = Resolve(pid, pathText);
    CheckExpected(element);
    string role = RoleOf(element, false);
    if (role.Length == 0) role = "element";
    bool secure = Flag(element, AutomationElement.IsPasswordProperty, false);
    Dictionary<string, object> result = new Dictionary<string, object>();
    try {
      switch (command) {
        case "press": {
          InvokePattern invoke; TogglePattern toggle; SelectionItemPattern selection; ExpandCollapsePattern expand;
          if (TryPattern(element, InvokePattern.Pattern, out invoke)) result["action"] = InvokeWithTimeout(invoke);
          else if (TryPattern(element, TogglePattern.Pattern, out toggle)) { toggle.Toggle(); result["action"] = "Toggle"; }
          else if (TryPattern(element, SelectionItemPattern.Pattern, out selection)) { selection.Select(); result["action"] = "Select"; }
          else if (TryPattern(element, ExpandCollapsePattern.Pattern, out expand)) {
            if (expand.Current.ExpandCollapseState == ExpandCollapseState.Collapsed) { expand.Expand(); result["action"] = "Expand"; }
            else { expand.Collapse(); result["action"] = "Collapse"; }
          } else throw Fail("NO_ACTION", "That " + role + " can't be pressed through UI Automation; use a click at its position instead.");
          return result;
        }
        case "show-menu": {
          ExpandCollapsePattern expand;
          if (!TryPattern(element, ExpandCollapsePattern.Pattern, out expand)) throw Fail("ACTION_FAILED", "That element has no menu UI Automation can open; use a right-click at its position instead.");
          expand.Expand();
          result["action"] = "Expand";
          return result;
        }
        case "increment":
        case "decrement": {
          RangeValuePattern range;
          if (!TryPattern(element, RangeValuePattern.Pattern, out range) || range.Current.IsReadOnly) throw Fail("ACTION_FAILED", "That element can't be changed that way.");
          double step = range.Current.SmallChange > 0 ? range.Current.SmallChange : 1;
          double target = command == "increment" ? range.Current.Value + step : range.Current.Value - step;
          if (range.Current.Maximum > range.Current.Minimum) target = Math.Max(range.Current.Minimum, Math.Min(range.Current.Maximum, target));
          range.SetValue(target);
          result["value"] = range.Current.Value.ToString("G", CultureInfo.InvariantCulture);
          return result;
        }
        case "focus": {
          element.SetFocus();
          Thread.Sleep(50);
          result["focused"] = Flag(element, AutomationElement.HasKeyboardFocusProperty, false);
          return result;
        }
        case "set-value": {
          if (secure) throw Fail("SECURE_FIELD", "HANNAH never types into password fields.");
          string value = Text("value");
          if (value == null) throw Fail("BAD_INPUT", "Give the text to put in the field.");
          ValuePattern pattern;
          if (!TryPattern(element, ValuePattern.Pattern, out pattern) || pattern.Current.IsReadOnly) throw Fail("NOT_SETTABLE", "That " + role + " doesn't accept text through UI Automation; focus it and type instead.");
          pattern.SetValue(value);
          result["value"] = ValueOf(element, role, false, 400) ?? "";
          return result;
        }
        default: { // select-text
          if (secure) throw Fail("SECURE_FIELD", "HANNAH never touches password fields.");
          TextPattern text;
          if (!TryPattern(element, TextPattern.Pattern, out text)) throw Fail("ACTION_FAILED", "That element's text can't be selected.");
          int location = Math.Max(0, Integer("location", 0));
          int length = Math.Max(0, Integer("length", 0));
          TextPatternRange range = text.DocumentRange.Clone();
          range.MoveEndpointByRange(TextPatternRangeEndpoint.End, range, TextPatternRangeEndpoint.Start);
          if (location > 0) range.Move(TextUnit.Character, location);
          if (length > 0) range.MoveEndpointByUnit(TextPatternRangeEndpoint.End, TextUnit.Character, length);
          range.Select();
          result["selected"] = Clip(range.GetText(401), 400) ?? "";
          return result;
        }
      }
    } catch (ElementNotAvailableException) {
      throw Fail("CHANGED", "The interface changed: that element went away. Look again before acting.");
    } catch (InvalidOperationException error) {
      throw Fail("ACTION_FAILED", "The app refused it (" + error.Message + ").");
    }
  }

  // ----- keyboard and mouse (SendInput, as a real device sends them) -----

  static void Send(List<INPUT> inputs) {
    if (inputs.Count == 0) return;
    INPUT[] list = inputs.ToArray();
    uint sent = SendInput((uint)list.Length, list, Marshal.SizeOf(typeof(INPUT)));
    if (sent != list.Length) throw Fail("INPUT_BLOCKED", "Windows didn't accept the input (error " + Marshal.GetLastWin32Error() + "). A secure screen (a UAC prompt or the lock screen) may be up, or the desktop isn't interactive.");
  }

  static INPUT KeyInput(ushort vk, ushort scan, uint flags) {
    INPUT item = new INPUT();
    item.type = INPUT_KEYBOARD;
    item.U.ki.wVk = vk;
    item.U.ki.wScan = scan;
    item.U.ki.dwFlags = flags;
    return item;
  }

  static INPUT MouseInput(int dx, int dy, int data, uint flags) {
    INPUT item = new INPUT();
    item.type = INPUT_MOUSE;
    item.U.mi.dx = dx;
    item.U.mi.dy = dy;
    item.U.mi.mouseData = unchecked((uint)data);
    item.U.mi.dwFlags = flags;
    return item;
  }

  static int[] VirtualScreen() {
    return new int[] { GetSystemMetrics(76), GetSystemMetrics(77), Math.Max(1, GetSystemMetrics(78)), Math.Max(1, GetSystemMetrics(79)) };
  }

  static double[] ScreenPoint(string prefix) {
    double? x = Number(prefix.Length == 0 ? "x" : prefix + "X");
    double? y = Number(prefix.Length == 0 ? "y" : prefix + "Y");
    if (!x.HasValue || !y.HasValue) throw Fail("BAD_INPUT", "Give x and y in screen pixels.");
    int[] screen = VirtualScreen();
    if (x.Value < screen[0] - 1 || x.Value > screen[0] + screen[2] + 1 || y.Value < screen[1] - 1 || y.Value > screen[1] + screen[3] + 1) throw Fail("OFF_SCREEN", "That point is off the screen.");
    return new double[] { x.Value, y.Value };
  }

  static INPUT MoveTo(double x, double y) {
    int[] screen = VirtualScreen();
    int dx = (int)Math.Round((x - screen[0]) * 65535.0 / Math.Max(1, screen[2] - 1));
    int dy = (int)Math.Round((y - screen[1]) * 65535.0 / Math.Max(1, screen[3] - 1));
    return MouseInput(dx, dy, 0, MOUSE_MOVE | MOUSE_ABSOLUTE | MOUSE_VIRTUALDESK);
  }

  static Dictionary<string, object> PointObject(double[] point) {
    Dictionary<string, object> result = new Dictionary<string, object>();
    result["x"] = point[0];
    result["y"] = point[1];
    return result;
  }

  static Dictionary<string, object> Click() {
    RequireForeground();
    double[] at = ScreenPoint("");
    bool right = Text("button") == "right";
    int count = Math.Max(1, Math.Min(Integer("count", 1), 3));
    Send(new List<INPUT> { MoveTo(at[0], at[1]) });
    Thread.Sleep(40);
    for (int click = 0; click < count; click++) {
      Send(new List<INPUT> { MouseInput(0, 0, 0, right ? MOUSE_RIGHTDOWN : MOUSE_LEFTDOWN), MouseInput(0, 0, 0, right ? MOUSE_RIGHTUP : MOUSE_LEFTUP) });
      Thread.Sleep(60);
    }
    Dictionary<string, object> result = PointObject(at);
    result["button"] = right ? "right" : "left";
    result["count"] = count;
    return result;
  }

  static Dictionary<string, object> Drag() {
    RequireForeground();
    double[] from = ScreenPoint("from");
    double[] to = ScreenPoint("to");
    Send(new List<INPUT> { MoveTo(from[0], from[1]) });
    Thread.Sleep(40);
    Send(new List<INPUT> { MouseInput(0, 0, 0, MOUSE_LEFTDOWN) });
    const int steps = 20;
    for (int step = 1; step <= steps; step++) {
      double t = (double)step / steps;
      Send(new List<INPUT> { MoveTo(from[0] + (to[0] - from[0]) * t, from[1] + (to[1] - from[1]) * t) });
      Thread.Sleep(15);
    }
    Send(new List<INPUT> { MouseInput(0, 0, 0, MOUSE_LEFTUP) });
    Dictionary<string, object> result = new Dictionary<string, object>();
    result["from"] = PointObject(from);
    result["to"] = PointObject(to);
    return result;
  }

  static Dictionary<string, object> Scroll() {
    RequireForeground();
    if (Number("x").HasValue) { double[] at = ScreenPoint(""); Send(new List<INPUT> { MoveTo(at[0], at[1]) }); Thread.Sleep(30); }
    int dy = Math.Max(-50, Math.Min(50, Integer("dy", 0)));
    int dx = Math.Max(-50, Math.Min(50, Integer("dx", 0)));
    // One unit is one wheel notch. As on macOS: positive dy scrolls up, positive dx scrolls left.
    List<INPUT> inputs = new List<INPUT>();
    if (dy != 0) inputs.Add(MouseInput(0, 0, dy * 120, MOUSE_WHEEL));
    if (dx != 0) inputs.Add(MouseInput(0, 0, -dx * 120, MOUSE_HWHEEL));
    Send(inputs);
    Dictionary<string, object> result = new Dictionary<string, object>();
    result["dx"] = dx;
    result["dy"] = dy;
    return result;
  }

  static bool FocusedIsSecure() {
    try {
      AutomationElement focused = AutomationElement.FocusedElement;
      return focused != null && Flag(focused, AutomationElement.IsPasswordProperty, false);
    } catch (Exception) { return false; }
  }

  static Dictionary<string, object> TypeText() {
    if (FocusedIsSecure()) throw Fail("SECURE_FIELD", "The focused field is a password field. HANNAH never types passwords.");
    string value = Text("text");
    if (string.IsNullOrEmpty(value)) throw Fail("BAD_INPUT", "Give the text to type.");
    RequireForeground();
    IntPtr window = GetForegroundWindow();
    List<INPUT> chunk = new List<INPUT>();
    int typed = 0;
    for (int index = 0; index < value.Length; index++) {
      char c = value[index];
      if (c == '\r' && index + 1 < value.Length && value[index + 1] == '\n') continue;
      if (c == '\n' || c == '\r') { chunk.Add(KeyInput(0x0D, 0, 0)); chunk.Add(KeyInput(0x0D, 0, KEY_UP)); }
      else if (c == '\t') { chunk.Add(KeyInput(0x09, 0, 0)); chunk.Add(KeyInput(0x09, 0, KEY_UP)); }
      else { chunk.Add(KeyInput(0, c, KEY_UNICODE)); chunk.Add(KeyInput(0, c, KEY_UNICODE | KEY_UP)); }
      typed += 1;
      if (chunk.Count >= 32 || index == value.Length - 1) {
        // Keys go to whatever is in front: if that changed mid-way, stop instead of typing into another window.
        if (GetForegroundWindow() != window) throw Fail("CHANGED", "The window in front changed while HANNAH was typing; she stopped after " + (typed - chunk.Count / 2) + " characters.");
        if (DateTime.UtcNow > deadline) throw Fail("TIMEOUT", "Typing took too long; HANNAH stopped after " + (typed - chunk.Count / 2) + " characters.");
        Send(chunk);
        chunk = new List<INPUT>();
        Thread.Sleep(12);
      }
    }
    Dictionary<string, object> result = new Dictionary<string, object>();
    result["typed"] = value.Length;
    return result;
  }

  static readonly Dictionary<string, ushort> KEY_CODES = new Dictionary<string, ushort> {
    { "return", 0x0D }, { "enter", 0x0D }, { "tab", 0x09 }, { "space", 0x20 }, { "delete", 0x08 }, { "backspace", 0x08 },
    { "escape", 0x1B }, { "esc", 0x1B }, { "forwarddelete", 0x2E }, { "insert", 0x2D },
    { "home", 0x24 }, { "end", 0x23 }, { "pageup", 0x21 }, { "pagedown", 0x22 },
    { "left", 0x25 }, { "up", 0x26 }, { "right", 0x27 }, { "down", 0x28 },
    { "f1", 0x70 }, { "f2", 0x71 }, { "f3", 0x72 }, { "f4", 0x73 }, { "f5", 0x74 }, { "f6", 0x75 },
    { "f7", 0x76 }, { "f8", 0x77 }, { "f9", 0x78 }, { "f10", 0x79 }, { "f11", 0x7A }, { "f12", 0x7B },
    { ";", 0xBA }, { "=", 0xBB }, { ",", 0xBC }, { "-", 0xBD }, { ".", 0xBE }, { "/", 0xBF }, { "`", 0xC0 },
    { "[", 0xDB }, { "\\", 0xDC }, { "]", 0xDD }, { "'", 0xDE },
  };
  // Keys that need the extended flag, so they aren't read as the number pad's.
  static readonly ushort[] EXTENDED_KEYS = { 0x2E, 0x2D, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0x5B };

  static ushort Modifier(string name) {
    switch (name.ToLowerInvariant()) {
      case "ctrl": case "control": return 0x11;
      case "shift": return 0x10;
      case "alt": case "option": case "opt": return 0x12;
      case "win": case "windows": case "super": return 0x5B;
      case "cmd": case "command": case "meta":
        throw Fail("BAD_INPUT", "There's no Command key on Windows: use ctrl for shortcuts (ctrl+s), or win for the Windows key.");
      default: throw Fail("BAD_INPUT", "Unknown modifier " + name + ". Use ctrl, shift, alt or win.");
    }
  }

  static INPUT VirtualKey(ushort vk, bool up) {
    uint flags = up ? KEY_UP : 0;
    if (Array.IndexOf(EXTENDED_KEYS, vk) >= 0) flags |= KEY_EXTENDED;
    return KeyInput(vk, (ushort)MapVirtualKey(vk, 0), flags);
  }

  static Dictionary<string, object> Key() {
    string name = (Text("key") ?? "").ToLowerInvariant();
    ushort code;
    if (!KEY_CODES.TryGetValue(name, out code)) {
      if (name.Length == 1 && ((name[0] >= 'a' && name[0] <= 'z') || (name[0] >= '0' && name[0] <= '9'))) code = (ushort)char.ToUpperInvariant(name[0]);
      else throw Fail("BAD_INPUT", "Unknown key. Use a letter, digit, or return, tab, space, delete, escape, arrows, home, end, page up/down, f1-f12.");
    }
    List<string> names = new List<string>();
    List<ushort> modifiers = new List<ushort>();
    object listed;
    if (input.TryGetValue("modifiers", out listed) && listed is object[]) {
      foreach (object item in (object[])listed) {
        string modifier = Convert.ToString(item, CultureInfo.InvariantCulture);
        modifiers.Add(Modifier(modifier));
        names.Add(modifier);
      }
    }
    RequireForeground();
    List<INPUT> inputs = new List<INPUT>();
    foreach (ushort modifier in modifiers) inputs.Add(VirtualKey(modifier, false));
    inputs.Add(VirtualKey(code, false));
    inputs.Add(VirtualKey(code, true));
    for (int index = modifiers.Count - 1; index >= 0; index--) inputs.Add(VirtualKey(modifiers[index], true));
    Send(inputs);
    Dictionary<string, object> result = new Dictionary<string, object>();
    result["key"] = name;
    result["modifiers"] = names;
    return result;
  }

  // ----- apps and windows -----

  /** Bring a window to the front. Windows lets a background process do that only in some cases: report what happened. */
  static bool BringToFront(TopWindow window) {
    IntPtr handle = new IntPtr(window.Handle);
    WindowPattern pattern;
    if (TryPattern(window.Element, WindowPattern.Pattern, out pattern)) {
      try { if (pattern.Current.WindowVisualState == WindowVisualState.Minimized) pattern.SetWindowVisualState(WindowVisualState.Normal); } catch (Exception) { }
    }
    if (handle != IntPtr.Zero && !SetForegroundWindow(handle)) {
      IntPtr foreground = GetForegroundWindow();
      uint ignored;
      uint foregroundThread = foreground == IntPtr.Zero ? 0 : GetWindowThreadProcessId(foreground, out ignored);
      uint thread = GetCurrentThreadId();
      if (foregroundThread != 0 && foregroundThread != thread && AttachThreadInput(thread, foregroundThread, true)) {
        SetForegroundWindow(handle);
        BringWindowToTop(handle);
        AttachThreadInput(thread, foregroundThread, false);
      }
    }
    try { window.Element.SetFocus(); } catch (Exception) { }
    Thread.Sleep(250);
    return handle != IntPtr.Zero && GetForegroundWindow() == handle;
  }

  static Dictionary<string, object> Activate() {
    int pid = TargetPid();
    List<TopWindow> windows = AppWindows(pid);
    if (windows.Count == 0) throw Fail("NO_WINDOW", "That app has no window to bring to the front.");
    int index = FocusedIndex(windows, GetForegroundWindow());
    BringToFront(windows[Math.Max(0, index)]);
    int foreground = ForegroundPid();
    Dictionary<string, object> result = new Dictionary<string, object>();
    result["app"] = AppObject(pid, foreground);
    result["frontmost"] = foreground == pid;
    return result;
  }

  static Dictionary<string, object> Quit() {
    int pid = TargetPid();
    // File Explorer is also the desktop and the taskbar: asking it to close opens Shut Down Windows.
    if (string.Equals(NamesOf(pid)[1], "explorer", StringComparison.OrdinalIgnoreCase)) throw Fail("REFUSED", "File Explorer is also the Windows desktop and taskbar, so HANNAH doesn't quit it. Close its folder windows instead.");
    bool asked = false;
    // A close request, like clicking X: the app can still ask to save. Never a kill.
    try { using (Process process = Process.GetProcessById(pid)) asked = process.CloseMainWindow(); } catch (Exception) { asked = false; }
    if (!asked) {
      foreach (TopWindow window in AppWindows(pid)) {
        WindowPattern pattern;
        if (TryPattern(window.Element, WindowPattern.Pattern, out pattern)) { try { pattern.Close(); asked = true; } catch (Exception) { } }
      }
    }
    if (!asked) throw Fail("ACTION_FAILED", "The app didn't accept the request to close.");
    Dictionary<string, object> result = new Dictionary<string, object>();
    result["app"] = AppObject(pid, ForegroundPid());
    return result;
  }

  static Dictionary<string, object> WindowCommand() {
    int pid = TargetPid();
    List<TopWindow> windows = AppWindows(pid);
    int index = Integer("index", FocusedIndex(windows, GetForegroundWindow()));
    if (index < 0 || index >= windows.Count) throw Fail("CHANGED", "That window isn't there any more.");
    TopWindow window = windows[index];
    string title = "";
    try { title = Clip(window.Element.Current.Name, 300) ?? ""; } catch (Exception) { }
    string expectTitle = Text("expectTitle");
    if (expectTitle != null && expectTitle != title) throw Fail("CHANGED", "That window's title changed. Look again before acting.");
    string action = Text("action") ?? "";
    WindowPattern pattern;
    bool hasPattern = TryPattern(window.Element, WindowPattern.Pattern, out pattern);
    try {
      switch (action) {
        case "raise":
          if (!BringToFront(window)) throw Fail("ACTION_FAILED", "Windows didn't let HANNAH bring that window to the front.");
          break;
        case "minimize":
          if (!hasPattern || !pattern.Current.CanMinimize) throw Fail("ACTION_FAILED", "That window can't be minimized.");
          pattern.SetWindowVisualState(WindowVisualState.Minimized);
          break;
        case "restore":
          if (!hasPattern) throw Fail("ACTION_FAILED", "That window can't be restored.");
          pattern.SetWindowVisualState(WindowVisualState.Normal);
          break;
        case "fullscreen": {
          // Windows has no general full screen for other apps' windows; maximizing is the closest.
          object onValue;
          bool wanted = !(input.TryGetValue("on", out onValue) && onValue is bool && !(bool)onValue);
          if (!hasPattern || (wanted && !pattern.Current.CanMaximize)) throw Fail("ACTION_FAILED", "That window can't be maximized.");
          pattern.SetWindowVisualState(wanted ? WindowVisualState.Maximized : WindowVisualState.Normal);
          break;
        }
        case "close":
          if (!hasPattern) throw Fail("ACTION_FAILED", "That window has no close button HANNAH can press.");
          pattern.Close();
          break;
        case "move":
        case "resize": {
          TransformPattern transform;
          if (!TryPattern(window.Element, TransformPattern.Pattern, out transform)) throw Fail("ACTION_FAILED", "That window can't be moved or resized.");
          if (hasPattern && pattern.Current.WindowVisualState != WindowVisualState.Normal) pattern.SetWindowVisualState(WindowVisualState.Normal);
          double? x = Number("x"), y = Number("y"), width = Number("width"), height = Number("height");
          if (x.HasValue && y.HasValue) {
            if (!transform.Current.CanMove) throw Fail("ACTION_FAILED", "That window can't be moved.");
            transform.Move(x.Value, y.Value);
          }
          if (width.HasValue && height.HasValue) {
            if (!transform.Current.CanResize) throw Fail("ACTION_FAILED", "That window can't be resized.");
            transform.Resize(Math.Max(100, width.Value), Math.Max(80, height.Value));
          }
          break;
        }
        default: throw Fail("BAD_INPUT", "A window action is raise, minimize, restore, fullscreen, close, move or resize.");
      }
    } catch (InvalidOperationException error) {
      throw Fail("ACTION_FAILED", "Windows refused it (" + error.Message + ").");
    }
    Thread.Sleep(300);
    IntPtr foreground = GetForegroundWindow();
    List<object> listed = new List<object>();
    List<TopWindow> after = AppWindows(pid);
    for (int position = 0; position < after.Count; position++) listed.Add(WindowObject(after[position], position, foreground));
    Dictionary<string, object> result = new Dictionary<string, object>();
    result["windows"] = listed;
    return result;
  }
}
'@

$raw = [Console]::In.ReadToEnd()

# 'hit' (loaded the kept DLL), 'built' (compiled it and kept it) or 'off' (compiled in memory).
$script:HelperCache = 'off'

function Get-HelperCacheFolder {
  $base = $env:LOCALAPPDATA
  if (-not $base) { $base = [System.IO.Path]::GetTempPath() }
  return (Join-Path $base 'HANNAH\uia-helper')
}

function Import-HelperAssembly([string]$Source, [string[]]$References) {
  $dll = $null
  $kept = $false
  try {
    $folder = Get-HelperCacheFolder
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
      $key = $Source + "`n" + [Environment]::Version.ToString() + "`n" + ($References -join "`n")
      $hash = -join ($sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($key)) | ForEach-Object { $_.ToString('x2') })
    } finally {
      $sha.Dispose()
    }
    $name = 'HannahUiaHelper-' + $hash.Substring(0, 32)
    $dll = Join-Path $folder ($name + '.dll')
    if (Test-Path -LiteralPath $dll) {
      $kept = $true
      Add-Type -Path $dll
      $script:HelperCache = 'hit'
    } else {
      [void][System.IO.Directory]::CreateDirectory($folder)
      # Compiled in a folder of this request's own, then moved: another request never loads a half-written file.
      $work = Join-Path $folder ('build-' + $PID)
      $temp = Join-Path $work ($name + '.dll')
      try {
        [void][System.IO.Directory]::CreateDirectory($work)
        $options = New-Object System.CodeDom.Compiler.CompilerParameters
        $options.GenerateInMemory = $false
        $options.GenerateExecutable = $false
        $options.IncludeDebugInformation = $false
        $options.OutputAssembly = $temp
        foreach ($reference in $References) { [void]$options.ReferencedAssemblies.Add($reference) }
        $provider = New-Object Microsoft.CSharp.CSharpCodeProvider
        try { $compiled = $provider.CompileAssemblyFromSource($options, $Source) } finally { $provider.Dispose() }
        # Warnings don't count (Add-Type -IgnoreWarnings did the same).
        $errors = @($compiled.Errors | Where-Object { -not $_.IsWarning })
        if ($errors.Count -gt 0) { throw ($errors[0].ToString()) }
        # Another request may have kept the same build meanwhile; either copy is the same code.
        if (-not (Test-Path -LiteralPath $dll)) { try { [System.IO.File]::Move($temp, $dll) } catch { } }
      } finally {
        if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue }
      }
      Add-Type -Path $dll
      $script:HelperCache = 'built'
      # Builds of earlier versions; one still loaded by a running request stays until next time.
      foreach ($old in @(Get-ChildItem -LiteralPath $folder -Filter 'HannahUiaHelper-*' -ErrorAction SilentlyContinue)) {
        if ($old.Name -ne ($name + '.dll')) { try { Remove-Item -LiteralPath $old.FullName -Force -ErrorAction Stop } catch { } }
      }
    }
  } catch {
    # A damaged or unreadable kept DLL: remove it so the next request builds it again.
    if ($kept -and -not ('HannahUiaHelper' -as [type])) { try { Remove-Item -LiteralPath $dll -Force -ErrorAction Stop } catch { } }
    $script:HelperCache = 'off'
  }
  if (-not ('HannahUiaHelper' -as [type])) {
    # -IgnoreWarnings: otherwise Windows PowerShell treats a compiler warning as an error.
    Add-Type -TypeDefinition $Source -ReferencedAssemblies $References -IgnoreWarnings
  }
}

try {
  foreach ($name in 'System.Xaml', 'WindowsBase', 'UIAutomationClient', 'UIAutomationTypes', 'System.Web.Extensions') { Add-Type -AssemblyName $name }
  $references = @(
    [System.Uri].Assembly.Location,                                         # System
    [System.Linq.Enumerable].Assembly.Location,                             # System.Core
    [System.Windows.Markup.ValueSerializer].Assembly.Location,             # System.Xaml (WindowsBase's types refer to it)
    [System.Windows.Rect].Assembly.Location,                                # WindowsBase
    [System.Windows.Automation.AutomationElement].Assembly.Location,       # UIAutomationClient
    [System.Windows.Automation.ControlType].Assembly.Location,             # UIAutomationTypes
    [System.Web.Script.Serialization.JavaScriptSerializer].Assembly.Location # System.Web.Extensions
  )
  Import-HelperAssembly $source $references
} catch {
  $reason = "Windows UI Automation couldn't be loaded, so HANNAH can't control apps here (" + $_.Exception.Message + ")."
  if ($Command -eq 'status' -or $Command -eq 'request-access') {
    Write-Answer (ConvertTo-Json -Compress @{ ok = $true; platform = 'win32'; accessibility = $false; reason = $reason })
    exit 0
  }
  Write-Answer (ConvertTo-Json -Compress @{ ok = $false; code = 'ACCESSIBILITY_UNAVAILABLE'; error = $reason })
  exit 1
}

$answer = [HannahUiaHelper]::Run($Command, $raw)
# status says whether the kept DLL was used (scripts/windows-control-check.mjs checks it on CI).
if ($Command -eq 'status' -and $answer.StartsWith('{"ok":true,')) { $answer = '{"ok":true,"helperCache":"' + $script:HelperCache + '",' + $answer.Substring(11) }
Write-Answer $answer
if ([HannahUiaHelper]::LastOk) { exit 0 } else { exit 1 }
