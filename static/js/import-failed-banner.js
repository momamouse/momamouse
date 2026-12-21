// Failed Import Banner Management
// Shows dismissible banner when imports fail after max retries

document.addEventListener("DOMContentLoaded", function() {
    const banner = document.getElementById("import-failed-banner");
    const closeButton = document.getElementById("import-failed-banner-close");
    const countElement = document.getElementById("import-failed-count");
    
    if (!banner || !closeButton || !countElement) {
        return; // Elements not found, exit gracefully
    }
    
    // Check if banner was dismissed
    const dismissed = localStorage.getItem("import-failed-banner-dismissed");
    
    // Fetch failed transfer count from API
    fetch("/api/stats/import-failed")
        .then(response => response.json())
        .then(data => {
            const failedCount = data.failed_count || 0;
            
            // Only show banner if there are failures and it wasn't dismissed
            if (failedCount > 0 && !dismissed) {
                countElement.textContent = failedCount;
                banner.classList.remove("hidden");
            }
        })
        .catch(error => {
            console.error("Failed to fetch failed imports:", error);
        });
    
    // Handle dismiss button click
    closeButton.addEventListener("click", function() {
        banner.classList.add("hidden");
        localStorage.setItem("import-failed-banner-dismissed", "true");
    });
});
