// Tutorial banner dismissal handler
// Matches behavior of momamouse says footer: dismissable per page view, reappears on reload unless disabled in settings
document.addEventListener('DOMContentLoaded', () => {
  const banner = document.getElementById('tutorial-banner');
  const closeBtn = document.getElementById('tutorial-banner-close');
  
  // Only proceed if banner exists on this page
  if (!banner) return;
  
  // Check if disabled in settings (injected by Flask context processor)
  const disabledInSettings = typeof disable_tutorial_messages !== 'undefined' ? disable_tutorial_messages : false;
  
  // Hide if disabled in settings
  if (disabledInSettings) {
    banner.classList.add('hidden');
    return;
  }
  
  // Show the banner (not hidden by default in HTML)
  banner.classList.remove('hidden');
  
  // Close button handler - only dismisses for current page view
  // Banner will reappear on next page load/navigation
  if (closeBtn) {
    closeBtn.addEventListener('click', () => {
      banner.classList.add('hidden');
    });
  }
});
