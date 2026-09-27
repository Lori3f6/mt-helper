import { renderBrushStatus } from "./brush.js";
import { renderMagicStatus } from "./magic.js";
import { receiveMessage } from "./messages.js";
import { state } from "./state.js";

export function connectStatusEvents() {
  if (!("EventSource" in window) || state.eventsSource) return;
  const events = new EventSource("/api/events");
  state.eventsSource = events;
  events.onopen = () => { state.eventsConnected = true; };
  events.onerror = () => { state.eventsConnected = false; };
  events.addEventListener("status", (event) => {
    try {
      const update = JSON.parse(event.data);
      if (update.brush) renderBrushStatus(update.brush);
      if (update.magic) renderMagicStatus(update.magic);
    } catch (_error) {
      // Ignore malformed events; EventSource will continue receiving updates.
    }
  });
  events.addEventListener("message", (event) => {
    try {
      receiveMessage(JSON.parse(event.data));
    } catch (_error) {
      // Ignore malformed messages; the server will keep the stream open.
    }
  });
}

export function disconnectStatusEvents() {
  if (state.eventsSource) state.eventsSource.close();
  state.eventsSource = null;
  state.eventsConnected = false;
}
