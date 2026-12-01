import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const desktop = { localChannelsStatus: vi.fn(), pollLocalChannels: vi.fn(), replyLocalChannel: vi.fn() };
vi.mock("../services/DesktopFiles", () => ({ desktopFilesAvailable: () => true, hannahDesktop: () => desktop }));
vi.mock("../services/api", () => ({ apiFetch: vi.fn(), apiUrl: (path: string) => path }));
vi.mock("../services/ModelRouting", () => ({ routingRequest: () => ({}) }));

beforeEach(() => {
  vi.resetModules();
  vi.useFakeTimers();
  desktop.localChannelsStatus.mockReset();
  desktop.pollLocalChannels.mockReset();
  desktop.replyLocalChannel.mockReset();
});
afterEach(() => vi.useRealTimers());

describe("local chat channels loop", () => {
  it("stays stopped when it is stopped while a check is in flight, and can be started again", async () => {
    let finish: (value: { channels: unknown[] }) => void = () => undefined;
    desktop.localChannelsStatus.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    const { startLocalChannelLoop } = await import("../services/LocalChannels");
    const stop = startLocalChannelLoop({ every: 1000 });
    await vi.advanceTimersByTimeAsync(1000);
    expect(desktop.localChannelsStatus).toHaveBeenCalledTimes(1);
    stop();
    finish({ channels: [] });
    await vi.advanceTimersByTimeAsync(10_000);
    // Before the fix the in-flight check rescheduled itself: the loop kept polling after it was stopped.
    expect(desktop.localChannelsStatus).toHaveBeenCalledTimes(1);

    desktop.localChannelsStatus.mockResolvedValue({ channels: [] });
    const stopAgain = startLocalChannelLoop({ every: 1000 });
    await vi.advanceTimersByTimeAsync(2000);
    expect(desktop.localChannelsStatus).toHaveBeenCalledTimes(3);
    stopAgain();
    await vi.advanceTimersByTimeAsync(5000);
    expect(desktop.localChannelsStatus).toHaveBeenCalledTimes(3);
  });
});
