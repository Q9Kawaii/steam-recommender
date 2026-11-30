/* Runs before first paint: restores the signed-in layout hint so reloads do not jump. */
document.documentElement.classList.add("js");
try { if (localStorage.getItem("sr_user") === "1") document.documentElement.setAttribute("data-auth", "user"); } catch (e) { /* storage blocked */ }
/* Right after sign-in localStorage is still empty: the server sets this plain flag cookie in /auth/callback. */
if (!document.documentElement.getAttribute("data-auth") && /(?:^|; )sr_hint=1/.test(document.cookie)) document.documentElement.setAttribute("data-auth", "user");
