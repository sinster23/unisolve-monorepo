// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render } from "@testing-library/react";
import LoadingScreen from "./LoadingScreen";

function getProgressBar(): Element {
  const bar = document.querySelector("sakuga-progress");
  if (!bar) {
    throw new Error("Expected <sakuga-progress> element to be rendered");
  }
  return bar;
}

async function dispatchSakugaDone(bar: Element): Promise<void> {
  // Flush customElements.whenDefined(...) microtasks before dispatching so the finish effect
  // clears its missing-script fallback and runs the normal completion path.
  await act(async () => {
    await Promise.resolve();
  });
  act(() => {
    bar.dispatchEvent(new CustomEvent("sakuga:done"));
  });
}

describe("LoadingScreen", () => {
  beforeEach(() => {
    vi.useFakeTimers();

    Object.defineProperty(window, "matchMedia", {
      configurable: true,
      writable: true,
      value: (query: string): MediaQueryList => ({
        matches: false,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(() => true),
      }),
    });

    vi.spyOn(window.customElements, "whenDefined").mockReturnValue(Promise.resolve(HTMLElement));
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("scenario 25: complete at ~0ms never finishes before the 3000ms floor, even if the bar is done early", async () => {
    const onFinished = vi.fn();

    render(<LoadingScreen fraction={1} complete={true} detail="All set." onFinished={onFinished} />);
    const bar = getProgressBar();

    // The bar reports done well before the floor...
    act(() => {
      vi.advanceTimersByTime(2000);
    });
    await dispatchSakugaDone(bar);
    expect(onFinished).not.toHaveBeenCalled();

    // ...but the screen still holds until the floor, and not a tick past it.
    act(() => {
      vi.advanceTimersByTime(999);
    });
    expect(onFinished).not.toHaveBeenCalled();

    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(onFinished).toHaveBeenCalledTimes(1);
  });

  it("scenario 26: complete after 3000ms proceeds without an extra 3s gate", async () => {
    const startedAt = Date.now();
    let elapsedAtFinish: number | null = null;
    const onFinished = vi.fn(() => {
      elapsedAtFinish = Date.now() - startedAt;
    });

    const { rerender } = render(
      <LoadingScreen
        fraction={0.5}
        complete={false}
        detail="1 of 2 platforms ready"
        onFinished={onFinished}
      />,
    );
    const bar = getProgressBar();

    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(onFinished).not.toHaveBeenCalled();

    rerender(<LoadingScreen fraction={1} complete={true} detail="All set." onFinished={onFinished} />);
    expect(onFinished).not.toHaveBeenCalled();

    await dispatchSakugaDone(bar);
    expect(onFinished).not.toHaveBeenCalled();

    act(() => {
      vi.advanceTimersByTime(199);
    });
    expect(onFinished).not.toHaveBeenCalled();

    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(onFinished).toHaveBeenCalledTimes(1);
    expect(elapsedAtFinish).toBe(3200);
  });

  it("scenario 27: warm load ramps the bar to 1 by 2000ms and leaves at the 3000ms floor", async () => {
    const onFinished = vi.fn();

    render(<LoadingScreen fraction={1} complete={true} detail="All set." onFinished={onFinished} />);
    const bar = getProgressBar();
    const set = vi.fn();
    (bar as unknown as { set: (n: number) => void }).set = set;
    const goals = () => set.mock.calls.map(([n]) => n as number);

    // Flush whenDefined(...) so the pacer starts.
    await act(async () => {
      await Promise.resolve();
    });

    // Halfway through the pace window the goal is roughly halfway up: 0.06 + 0.94 * 0.5.
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    const mid = goals().at(-1) as number;
    expect(mid).toBeGreaterThan(0.45);
    expect(mid).toBeLessThan(0.6);

    // It is still short of 1 right up to the end of the window, then lands on exactly 1.
    act(() => {
      vi.advanceTimersByTime(999);
    });
    expect(goals().at(-1) as number).toBeLessThan(1);
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(goals().at(-1)).toBe(1);

    // The goal only ever moves forward (Sakuga resets the bar if it drops).
    expect(goals()).toEqual([...goals()].sort((a, b) => a - b));

    // The bar arrives ~800ms later (see BAR_SETTLE_MS); the screen leaves at the floor.
    act(() => {
      vi.advanceTimersByTime(800);
    });
    await dispatchSakugaDone(bar);
    expect(onFinished).not.toHaveBeenCalled();

    act(() => {
      vi.advanceTimersByTime(199);
    });
    expect(onFinished).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(onFinished).toHaveBeenCalledTimes(1);
  });

  it("scenario 28: if Sakuga never registers, a warm load still waits for the floor", () => {
    vi.spyOn(window.customElements, "whenDefined").mockReturnValue(
      new Promise<CustomElementConstructor>(() => {}),
    );
    const onFinished = vi.fn();

    render(<LoadingScreen fraction={1} complete={true} detail="All set." onFinished={onFinished} />);

    act(() => {
      vi.advanceTimersByTime(2999);
    });
    expect(onFinished).not.toHaveBeenCalled();

    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(onFinished).toHaveBeenCalledTimes(1);
  });

  it("scenario 29: data arriving after the pace window sends the bar straight to 1", async () => {
    const onFinished = vi.fn();

    const { rerender } = render(
      <LoadingScreen fraction={0.5} complete={false} detail="1 of 2 platforms ready" onFinished={onFinished} />,
    );
    const bar = getProgressBar();
    const set = vi.fn();
    (bar as unknown as { set: (n: number) => void }).set = set;

    act(() => {
      vi.advanceTimersByTime(2500);
    });

    rerender(<LoadingScreen fraction={1} complete={true} detail="All set." onFinished={onFinished} />);
    await act(async () => {
      await Promise.resolve();
    });

    expect(set).toHaveBeenLastCalledWith(1);
  });
});
