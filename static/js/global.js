//---------------------------------------------//
//  PWA Script
//---------------------------------------------//
if ("serviceWorker" in navigator) {
  window.addEventListener("load", function () {
    navigator.serviceWorker.register("/sw.js").then(
      function (registration) {
        console.log(
          "ServiceWorker registration successful with scope: ",
          registration.scope
        );
      },
      function (err) {
        console.log("ServiceWorker registration failed: ", err);
      }
    );
  });
}

//---------------------------------------------//
//  Copy MAM_ID script
//---------------------------------------------//
function copyToken() {
  var copyText = document.getElementById("mamToken");
  var tempTextarea = document.createElement("textarea");
  tempTextarea.value = copyText.value;
  document.body.appendChild(tempTextarea);
  tempTextarea.style.position = "absolute";
  tempTextarea.style.left = "-9999px";
  tempTextarea.readOnly = true;
  tempTextarea.select();
  tempTextarea.setSelectionRange(0, 99999);
  try {
    var successful = document.execCommand("copy");
    alert(successful ? "Copied MAM Token!" : "Failed to copy the MAM Token.");
  } catch (err) {
    alert("Error: Unable to copy the MAM Token.");
  }
  document.body.removeChild(tempTextarea);
}

//---------------------------------------------//
//  Next run countdown script
//---------------------------------------------//
document.addEventListener("DOMContentLoaded", function () {
  function startCountdown() {
    const countdownElement = document.getElementById("countdown");

    function updateCountdown() {
      const now = new Date();
      const [hours, minutes, seconds] = nextRunTime.split(":").map(Number);

      // Set the target time for today
      const target = new Date(
        now.getFullYear(),
        now.getMonth(),
        now.getDate(),
        hours,
        minutes,
        seconds
      );

      // If the target time has passed, move it to the next day
      if (target <= now) {
        target.setDate(target.getDate() + 1);
      }

      const diff = target - now;

      if (diff > 0) {
        const hrs = Math.floor(diff / (1000 * 60 * 60));
        const mins = Math.floor((diff % (1000 * 60 * 60)) / (1000 * 60));
        const secs = Math.floor((diff % (1000 * 60)) / 1000);

        countdownElement.textContent = `${hrs}h ${mins}m ${secs}s`;
      } else {
        location.reload();
      }
    }

    updateCountdown(); // Initial update
    setInterval(updateCountdown, 1000); // Update every second
  }

  startCountdown();
});

//---------------------------------------------//
//  Blurring script (formerly for the mamToken field)
//---------------------------------------------//
// document.addEventListener('DOMContentLoaded', function () {
//   document.getElementById('tokenBlurToggle').addEventListener('click', function () {
//     const mamToken = document.getElementById('mamToken');
//     if (mamToken.classList.contains('blurred')) {
//       mamToken.classList.remove('blurred');
//     } else {
//       mamToken.classList.add('blurred');
//     }
//   });
// });

//---------------------------------------------//
//  Token reveal script
//---------------------------------------------//
document.addEventListener('DOMContentLoaded', function () {
  const mamToken = document.getElementById('mamToken');
  const tokenBlurToggle = document.getElementById('tokenBlurToggle');

  tokenBlurToggle.addEventListener('click', function () {
    mamToken.type = mamToken.type === 'password' ? 'text' : 'password';
  });
});