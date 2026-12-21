// Failed import banner
// Dismissing it remembers when the newest failure happened, so it only comes back for newer ones

document.addEventListener("DOMContentLoaded", function() {
    const banner = document.getElementById("import-failed-banner");
    const closeButton = document.getElementById("import-failed-banner-close");
    const countElement = document.getElementById("import-failed-count");

    if (!banner || !closeButton || !countElement) {
        return;
    }

    const KEY = "import-failed-banner-dismissed-at";
    let latestFailedAt = null;

    // the old flag hid the banner for good, including for new failures
    try { localStorage.removeItem("import-failed-banner-dismissed"); } catch (e) { /* private mode */ }

    let dismissedAt = 0;
    try { dismissedAt = parseFloat(localStorage.getItem(KEY)) || 0; } catch (e) { dismissedAt = 0; }

    fetch("/api/stats/import-failed")
        .then(response => response.json())
        .then(data => {
            const failedCount = data.failed_count || 0;
            latestFailedAt = data.latest_failed_at || null;

            if (failedCount > 0 && (!latestFailedAt || latestFailedAt > dismissedAt)) {
                countElement.textContent = failedCount;
                banner.classList.remove("hidden");
            }
        })
        .catch(error => {
            console.error("Failed to fetch failed imports:", error);
        });

    closeButton.addEventListener("click", function() {
        banner.classList.add("hidden");
        if (latestFailedAt) {
            try { localStorage.setItem(KEY, String(latestFailedAt)); } catch (e) { /* not remembered */ }
        }
    });
});
