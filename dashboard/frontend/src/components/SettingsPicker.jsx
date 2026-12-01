"use client";

import { useId, useLayoutEffect, useRef, useState } from "react";
import Icon from "./Icon.jsx";

// `bare`: the trigger joins a track its parent draws (the competition page's bar, § 82) instead of its own.
// `display`: what the trigger shows when it differs from `text` (a shorter word on a phone); `text` stays its name.
export default function SettingsPicker({ pane, icon, label, text, display, disabled, triggerClassName, controlId, value, optionCount, className = "", bare = false, children }) {
  const id = useId();
  const trigger = useRef(null);
  const dialog = useRef(null);
  const [open, setOpen] = useState(false);
  const close = () => setOpen(false);

  useLayoutEffect(() => {
    if (!open) return;
    const box = dialog.current;
    const button = trigger.current;
    // Only lock body scroll on mobile sheets (<= 640px); desktop popovers must not trigger
    // full-document overflow reflow and scrollbar layout shift.
    const isMobileSheet = window.matchMedia("(max-width: 640px)").matches;
    const prevOverflow = isMobileSheet ? document.body.style.overflow : null;
    if (isMobileSheet) document.body.style.overflow = "hidden";
    box.showModal();
    const position = () => {
      // Batch all geometry reads before style writes to prevent forced reflow.
      const anchor = button.getBoundingClientRect();
      const { width, height } = box.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      const left = Math.max(12, Math.min(anchor.left, vw - width - 12));
      const top = Math.max(12, Math.min(anchor.bottom + 10, vh - height - 12));
      box.style.setProperty("--picker-left", `${left}px`);
      box.style.setProperty("--picker-top", `${top}px`);
    };
    position();
    const observer = new ResizeObserver(position);
    observer.observe(box);
    window.addEventListener("resize", position);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", position);
      box.close();
      if (isMobileSheet) document.body.style.overflow = prevOverflow;
      button.focus({ preventScroll: true });
    };
  }, [open]);

  const button = (
    <button
      type="button"
      ref={trigger}
      id={controlId}
      data-value={value}
      data-option-count={optionCount}
      className={triggerClassName || "home-settings-segment"}
      aria-label={triggerClassName ? label : `${label} : ${text}`}
      aria-haspopup="dialog"
      aria-expanded={open}
      aria-controls={open ? id : undefined}
      disabled={disabled}
      onClick={() => setOpen(true)}
    >
      {!triggerClassName && icon && <Icon name={icon} />}
      <span>{display ?? text}</span>
      {!triggerClassName && <Icon name="chevron" className="home-settings-chevron" />}
    </button>
  );

  return (
    <div className={`settings-picker ${className}`.trim()}>
      {triggerClassName || bare ? button : <div className="home-settings">{button}</div>}
      {open && (
        <dialog
          id={id}
          ref={dialog}
          className="home-settings-panel settings-picker-panel"
          data-pane={pane}
          aria-label={label}
          onCancel={(event) => {
            event.preventDefault();
            event.stopPropagation();
            close();
          }}
          onClick={(event) => {
            if (event.target !== event.currentTarget) return;
            const box = event.currentTarget.getBoundingClientRect();
            if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom)
              close();
          }}
        >
          <div className="home-settings-pane">{children(close)}</div>
        </dialog>
      )}
    </div>
  );
}
