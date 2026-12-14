// Runs before the first paint (loaded from index.html).
// 1. The desktop and mobile apps get the "native-app" class, which shows the boot splash.
// 2. The chosen text size (Settings → Appearance) is applied so nothing jumps.
// 3. The web fonts load without blocking the first paint (system fonts show until they arrive).
//    A script-inserted stylesheet doesn't block rendering, and needs no inline handler (the
//    desktop app's content security policy allows only the app's own scripts).
(function () {
  var protocol = location.protocol, origin = location.origin;
  if (protocol === "capacitor:" || protocol === "capacitor-electron:" || origin === "https://localhost") document.documentElement.classList.add("native-app");
  try {
    var size = window.localStorage.getItem("hannah.textSize");
    if (size === "large" || size === "larger") document.documentElement.setAttribute("data-text-size", size);
  } catch (error) {}
  try {
    var fonts = document.createElement("link");
    fonts.rel = "stylesheet";
    fonts.href = "https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@400;500;600;700;800&display=swap";
    document.head.appendChild(fonts);
  } catch (error) {}
})();
