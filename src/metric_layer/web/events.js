// Live updates from ml dev's GET /api/events: a changed dashboard redraws, a
// finished build reloads, a pending one shows a banner (contracts.md 2.5.6).
// Track P1 writes it; until then the server reports features.events false and
// the page checks /project every two seconds while the project isn't built.
// listen(view, handlers) returns a function that stops listening.

export function listen(view, handlers) {
  return () => {};
}
