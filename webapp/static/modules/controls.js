

export function renderServiceToggle(button, service, enabled, running, pendingAction) {
  if (!button) return;
  const stopping = !enabled && running;
  const starting = pendingAction === "start";
  const pending = Boolean(pendingAction);
  const active = enabled || running;
  const label = starting
    ? `正在启用${service}…`
    : pending || stopping
      ? `正在停止${service}…`
      : active
        ? `停止${service}`
        : `开始${service}`;
  const useStopStyle = pendingAction === "stop" || stopping || (!starting && active);
  button.textContent = label;
  button.disabled = pending || stopping;
  button.classList.toggle("start", !useStopStyle);
  button.classList.toggle("stop", useStopStyle);
  if (pending || stopping) button.setAttribute("aria-busy", "true");
  else button.removeAttribute("aria-busy");
}

export function nextServiceToggleAction(enabled, running, pendingAction) {
  if (pendingAction || (!enabled && running)) return "";
  return enabled || running ? "stop" : "start";
}
