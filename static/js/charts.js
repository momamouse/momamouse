// Chart rendering module for connection history dashboard
// Fetches pre-aggregated data from API and renders Chart.js doughnut charts

export class ChartRenderer {
  constructor() {
    this.isDark = document.documentElement.classList.contains('dark');
    this.textColor = this.isDark ? '#e5e7eb' : '#1f2937';
    this.gridColor = this.isDark ? '#374151' : '#e5e7eb';
    this.triggerColors = ['#0e9f6e', '#31c48d', '#84e1bc', '#046c4e', '#03543f'];
  }

  /**
   * Fetch chart data from /api/stats/charts endpoint
   * Returns: { successCount, failCount, triggerTypes, messages }
   */
  async fetchChartData() {
    try {
      const response = await fetch('/api/stats/charts', {
        method: 'GET',
        credentials: 'same-origin',  // Authenticated by the logged-in session
        headers: {
          'Content-Type': 'application/json'
        }
      });

      if (!response.ok) {
        throw new Error(`API returned ${response.status}: ${response.statusText}`);
      }

      const result = await response.json();
      
      if (result.status === 'error') {
        throw new Error(result.error || 'Unknown API error');
      }

      return result.data;
    } catch (error) {
      console.error('Failed to fetch chart data:', error);
      throw error;
    }
  }

  /**
   * Render connection status doughnut chart (successful vs. failed)
   */
  renderStatusChart(successCount, failCount) {
    const ctx = document.getElementById('statusChart').getContext('2d');
    
    new Chart(ctx, {
      type: 'doughnut',
      data: {
        labels: ['Successful', 'Failed'],
        datasets: [{
          data: [successCount, failCount],
          backgroundColor: ['#0e9f6e', '#f05252'],
          borderWidth: 2,
          borderColor: this.isDark ? '#111c18' : '#c6ead5'
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: true,
        plugins: {
          legend: {
            position: 'bottom',
            labels: {
              color: this.textColor,
              padding: 15
            }
          },
          tooltip: {
            callbacks: {
              label: (context) => {
                const total = context.dataset.data.reduce((a, b) => a + b, 0);
                const percentage = ((context.parsed / total) * 100).toFixed(1);
                return `${context.label}: ${context.parsed} (${percentage}%)`;
              }
            }
          }
        }
      }
    });
  }

  /**
   * Render trigger types doughnut chart
   */
  renderTriggerChart(triggerTypes) {
    const ctx = document.getElementById('triggerChart').getContext('2d');
    
    new Chart(ctx, {
      type: 'doughnut',
      data: {
        labels: Object.keys(triggerTypes),
        datasets: [{
          data: Object.values(triggerTypes),
          backgroundColor: this.triggerColors,
          borderWidth: 2,
          borderColor: this.isDark ? '#111c18' : '#c6ead5'
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: true,
        plugins: {
          legend: {
            position: 'bottom',
            labels: {
              color: this.textColor,
              padding: 15
            }
          },
          tooltip: {
            callbacks: {
              label: (context) => {
                const total = context.dataset.data.reduce((a, b) => a + b, 0);
                const percentage = ((context.parsed / total) * 100).toFixed(1);
                return `${context.label}: ${context.parsed} (${percentage}%)`;
              }
            }
          }
        }
      }
    });
  }

  /**
   * Render message types doughnut chart
   */
  renderMessageChart(messages) {
    const ctx = document.getElementById('messageChart').getContext('2d');
    
    new Chart(ctx, {
      type: 'doughnut',
      data: {
        labels: Object.keys(messages),
        datasets: [{
          data: Object.values(messages),
          backgroundColor: this.triggerColors,
          borderWidth: 2,
          borderColor: this.isDark ? '#111c18' : '#c6ead5'
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: true,
        plugins: {
          legend: {
            position: 'bottom',
            labels: {
              color: this.textColor,
              padding: 15
            }
          },
          tooltip: {
            callbacks: {
              label: (context) => {
                const total = context.dataset.data.reduce((a, b) => a + b, 0);
                const percentage = ((context.parsed / total) * 100).toFixed(1);
                return `${context.label}: ${context.parsed} (${percentage}%)`;
              }
            }
          }
        }
      }
    });
  }

  /**
   * Show error message if chart loading fails
   */
  showErrorMessage(errorText) {
    const graphsSection = document.getElementById('graphsSection');
    if (graphsSection) {
      const errorDiv = document.createElement('div');
      errorDiv.className = 'p-4 mb-4 text-sm text-red-800 rounded-lg bg-red-50 dark:bg-gray-800 dark:text-red-400';
      errorDiv.innerHTML = `
        <span class="font-medium">Error loading charts:</span> ${errorText}
        <p class="mt-2 text-xs">The charts will retry automatically when you refresh the page.</p>
      `;
      graphsSection.insertBefore(errorDiv, graphsSection.firstChild);
    }
  }

  /**
   * Initialize all charts by fetching data from API and rendering
   */
  async initializeAllCharts() {
    try {
      // Show loading spinner
      const loadingEl = document.getElementById('chartsLoading');
      const chartsContainer = document.getElementById('chartsContainer');
      
      if (loadingEl) loadingEl.classList.remove('hidden');
      if (chartsContainer) chartsContainer.classList.add('hidden');

      // Fetch chart data from API
      const data = await this.fetchChartData();

      // Configure Chart.js defaults
      Chart.defaults.color = this.textColor;
      Chart.defaults.borderColor = this.gridColor;

      // Render status chart immediately
      this.renderStatusChart(data.successCount, data.failCount);

      // Defer trigger and message charts with requestIdleCallback
      const renderTriggerChart = () => {
        this.renderTriggerChart(data.triggerTypes);
        
        // Defer message chart after trigger chart
        const renderMessageChart = () => {
          this.renderMessageChart(data.messages);
        };
        
        if ('requestIdleCallback' in window) {
          requestIdleCallback(renderMessageChart, { timeout: 1000 });
        } else {
          setTimeout(renderMessageChart, 0);
        }
      };

      if ('requestIdleCallback' in window) {
        requestIdleCallback(renderTriggerChart, { timeout: 1000 });
      } else {
        setTimeout(renderTriggerChart, 0);
      }

      // Hide loading spinner and show charts
      if (loadingEl) loadingEl.classList.add('hidden');
      if (chartsContainer) chartsContainer.classList.remove('hidden');

    } catch (error) {
      console.error('Chart initialization failed:', error);
      
      // Hide loading spinner
      const loadingEl = document.getElementById('chartsLoading');
      if (loadingEl) loadingEl.classList.add('hidden');
      
      // Show error message
      this.showErrorMessage(error.message || 'Failed to load chart data from server');
    }
  }
}
