import { Children, useCallback, useEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";

const SAVED_WIDTHS = "resmgr-studio.column-widths";
const DEFAULT_WIDTHS = [30, 40, 30];
const MIN_PX = 280; // no column gets narrower than this while dragging
const KEY_STEP = 2; // percent per arrow-key press

function loadWidths(count: number): number[] {
  try {
    const saved = JSON.parse(localStorage.getItem(SAVED_WIDTHS) ?? "null");
    if (Array.isArray(saved) && saved.length === count && saved.every((n) => typeof n === "number" && n > 0)) {
      return saved;
    }
  } catch {
    /* fall through to the defaults */
  }
  return DEFAULT_WIDTHS.slice(0, count);
}

/**
 * Three columns side by side with draggable dividers between them.
 * Drag a divider (or focus it and use the arrow keys) to resize; double-click it to reset.
 * Widths are kept as percentages and saved in localStorage. On narrow screens the CSS
 * stacks the columns and hides the dividers.
 */
export function ResizableColumns({ children }: { children: ReactNode }) {
  const panes = Children.toArray(children);
  const [widths, setWidths] = useState<number[]>(() => loadWidths(panes.length));
  const [dragging, setDragging] = useState<number | null>(null);
  const container = useRef<HTMLElement>(null);

  useEffect(() => localStorage.setItem(SAVED_WIDTHS, JSON.stringify(widths)), [widths]);

  /** Move divider `i` (between pane i and i+1) so that the left pane ends at `leftPct` of the total. */
  const moveDivider = useCallback((i: number, leftPct: number) => {
    setWidths((w) => {
      const total = container.current?.clientWidth ?? 1200;
      const minPct = (MIN_PX / total) * 100;
      const before = w.slice(0, i).reduce((a, b) => a + b, 0);
      const pair = w[i] + w[i + 1];
      const left = Math.min(Math.max(leftPct - before, minPct), pair - minPct);
      if (pair - 2 * minPct <= 0) return w; // window too narrow to resize
      const next = [...w];
      next[i] = left;
      next[i + 1] = pair - left;
      return next;
    });
  }, []);

  const onPointerDown = (i: number) => (e: PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    setDragging(i);
  };

  const onPointerMove = (i: number) => (e: PointerEvent<HTMLDivElement>) => {
    if (dragging !== i || !container.current) return;
    const box = container.current.getBoundingClientRect();
    moveDivider(i, ((e.clientX - box.left) / box.width) * 100);
  };

  const onPointerUp = (e: PointerEvent<HTMLDivElement>) => {
    if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
    setDragging(null);
  };

  const onKeyDown = (i: number) => (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    const before = widths.slice(0, i + 1).reduce((a, b) => a + b, 0);
    moveDivider(i, before + (e.key === "ArrowLeft" ? -KEY_STEP : KEY_STEP));
  };

  const reset = () => setWidths(DEFAULT_WIDTHS.slice(0, panes.length));

  // Grid tracks: pane, divider, pane, divider, pane.
  const tracks = widths.map((w) => `minmax(0, ${w}fr)`).join(" 7px ");

  return (
    <main
      ref={container}
      className={`columns resizable${dragging !== null ? " is-dragging" : ""}`}
      style={{ ["--column-tracks" as string]: tracks }}
    >
      {panes.map((pane, i) => (
        <PaneWithDivider key={i} last={i === panes.length - 1}
          divider={
            <div
              className={`col-divider${dragging === i ? " active" : ""}`}
              role="separator"
              aria-orientation="vertical"
              aria-label="Drag to resize the columns. Double-click to reset."
              aria-valuenow={Math.round(widths[i])}
              tabIndex={0}
              title="Drag to resize · double-click to reset"
              onPointerDown={onPointerDown(i)}
              onPointerMove={onPointerMove(i)}
              onPointerUp={onPointerUp}
              onPointerCancel={onPointerUp}
              onDoubleClick={reset}
              onKeyDown={onKeyDown(i)}
            />
          }
        >
          {pane}
        </PaneWithDivider>
      ))}
    </main>
  );
}

function PaneWithDivider({ children, divider, last }: { children: ReactNode; divider: ReactNode; last: boolean }) {
  return (
    <>
      {children}
      {!last && divider}
    </>
  );
}
