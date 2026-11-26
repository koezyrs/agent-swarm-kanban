import { api } from "./api";
import { T } from "./i18n";
import type { Task } from "./types";

/** A phone or tablet: no mouse, so Orca's desktop window is not where the person is. */
export function onPhone(): boolean {
  try {
    return window.matchMedia("(pointer: coarse)").matches && !window.matchMedia("(hover: hover)").matches;
  } catch {
    return false;
  }
}

/**
 * Open the agent's chat where the person is. On a computer the server brings the
 * session to the front in Orca. On a phone it opens the Orca Mobile app: Orca's
 * links to one session need the phone's own id for the computer, which only the
 * app knows, so the person picks the workspace there. Returns a note to show.
 */
export async function openAgentChat(task: Pick<Task, "id" | "branch_name">): Promise<string> {
  if (onPhone()) {
    window.location.href = "orca://";
    return T.orcaMobileOpened(task.branch_name || task.id);
  }
  await api.openSession(task.id);
  return T.sessionOpened;
}
