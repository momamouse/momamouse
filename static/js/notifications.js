// Flash notification handler
document.addEventListener('DOMContentLoaded', () => {
  const notificationContainer = document.getElementById('notification-container');
  if (notificationContainer) {
    const closeButtons = notificationContainer.querySelectorAll('.close-btn');
    closeButtons.forEach(button => {
      button.addEventListener('click', (event) => {
        const notification = event.target.parentNode;
        notification.remove();
      });
    });
    // Auto-hide notifications after 5 seconds
    setTimeout(() => {
      const notifications = notificationContainer.querySelectorAll('div');
      notifications.forEach(notification => {
        notification.remove();
      });
    }, 5000);
  }
});
