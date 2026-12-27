/** Whether the person is typing, so single-key shortcuts must leave the key alone. */
export function isTyping(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  return !!el && (el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName));
}

/**
 * Whether a page's single-key shortcut may act on this key: not while typing, not under a dialog or menu, not with a
 * modifier held, and not when another shortcut already took it (the letter after G belongs to "go to").
 */
export function isPageKey(e: KeyboardEvent): boolean {
  if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || isTyping(e.target)) return false;
  return !document.querySelector('[aria-modal="true"], [role="menu"]');
}
