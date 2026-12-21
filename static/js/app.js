(function () {
    "use strict";

    // 1. Confirmation prompt for forms with data-confirm (avoids inline onsubmit for strict CSP).
    document.querySelectorAll("form[data-confirm]").forEach(function (form) {
        form.addEventListener("submit", function (event) {
            var message = form.getAttribute("data-confirm");
            if (message && !window.confirm(message)) {
                event.preventDefault();
            }
        });
    });

    // 2. Live client-side search filter on Dashboard.
    var searchInput = document.getElementById("meeting-search");
    var meetingsList = document.getElementById("meetings-list");
    if (searchInput && meetingsList) {
        var countEl = document.getElementById("search-count");
        var emptyEl = document.getElementById("no-search-results");
        var items = Array.from(meetingsList.querySelectorAll(".meeting-card"));
        var total = items.length;

        searchInput.addEventListener("input", function () {
            var query = searchInput.value.trim().toLowerCase();
            var visible = 0;

            items.forEach(function (item) {
                var haystack = item.getAttribute("data-search") || "";
                var matched = !query || haystack.indexOf(query) !== -1;
                item.style.display = matched ? "" : "none";
                if (matched) visible += 1;
            });

            if (countEl) {
                countEl.textContent = visible + " of " + total;
            }
            if (emptyEl) {
                emptyEl.hidden = visible > 0;
            }
        });
    }

    // 3. Toggle manual link field vs. auto-generated Jitsi Meet note on Meeting Form.
    var platformSelect = document.getElementById("platform");
    var linkGroup = document.getElementById("meeting-link-group");
    var jitsiNote = document.getElementById("jitsi-link-note");
    if (platformSelect && linkGroup && jitsiNote) {
        var updateLinkField = function () {
            var isJitsi = platformSelect.value === "Jitsi Meet";
            linkGroup.hidden = isJitsi;
            jitsiNote.hidden = !isJitsi;
        };
        platformSelect.addEventListener("change", updateLinkField);
        updateLinkField();
    }

    // 4. Copy-to-clipboard behavior for the Copy Post button on Meeting Detail.
    var copyBtn = document.getElementById("copy-post-btn");
    var postElement = document.getElementById("announcement-post");
    if (copyBtn && postElement) {
        var showCopiedFeedback = function () {
            copyBtn.textContent = "Copied!";
            window.setTimeout(function () {
                copyBtn.textContent = "Copy Post";
            }, 2000);
        };

        copyBtn.addEventListener("click", function () {
            var text = postElement.textContent;
            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(text).then(showCopiedFeedback);
            } else {
                var temp = document.createElement("textarea");
                temp.value = text;
                temp.style.position = "fixed";
                temp.style.opacity = "0";
                document.body.appendChild(temp);
                temp.select();
                document.execCommand("copy");
                document.body.removeChild(temp);
                showCopiedFeedback();
            }
        });
    }
})();
