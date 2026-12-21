// Web Worker for processing chart data off the main thread
// This eliminates 280ms of main thread blocking that causes high INP scores

self.onmessage = function(e) {
  const { data, isDark } = e.data;
  
  // Parse connection history data (columns: timestamp, ip, connection, successful, message, trigger_type)
  let successCount = 0;
  let failCount = 0;
  const triggerTypes = {};
  const messages = {};

  data.forEach(row => {
    // Column 3: successful (0 or 1)
    if (row[3] === 1) successCount++;
    else failCount++;

    // Column 5: trigger_type
    const trigger = row[5] || 'Unknown';
    triggerTypes[trigger] = (triggerTypes[trigger] || 0) + 1;

    // Column 4: message
    const msg = row[4] || 'No Message';
    messages[msg] = (messages[msg] || 0) + 1;
  });

  // Get theme colors
  const textColor = isDark ? '#e5e7eb' : '#1f2937';
  const gridColor = isDark ? '#374151' : '#e5e7eb';

  // Return processed data to main thread
  self.postMessage({
    successCount,
    failCount,
    triggerTypes,
    messages,
    textColor,
    gridColor
  });
};
