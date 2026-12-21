module.exports = {
    proxy: "http://localhost:5000", // Your Flask app's address
    files: ["static/dist/*.css", "templates/**/*.html"], // Files to watch
    open: false, // Prevent BrowserSync from automatically opening a new tab
    port: 5173,
};