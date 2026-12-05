(function () {
    var button = document.querySelector(".reply-toggle");
    var list = document.getElementById("reply-list");
    if (!button || !list) {
        return;
    }
    button.addEventListener("click", function () {
        var expanded = button.getAttribute("aria-expanded") === "true";
        button.setAttribute("aria-expanded", expanded ? "false" : "true");
        button.textContent = (expanded ? "Show" : "Hide") +
            " replies (" + list.querySelectorAll(".reply-card").length + ")";
        list.hidden = expanded;
    });
})();
