(function () {
    "use strict";

    var modal = document.querySelector("[data-channel-modal]");
    var openButton = document.querySelector("[data-channel-modal-open]");
    if (!modal || !openButton) {
        return;
    }

    function openModal() {
        modal.hidden = false;
        document.body.classList.add("channel-modal-open");
        var firstField = modal.querySelector("input:not([type='hidden'])");
        if (firstField) {
            firstField.focus();
        }
    }

    function closeModal() {
        modal.hidden = true;
        document.body.classList.remove("channel-modal-open");
        openButton.focus();
    }

    openButton.addEventListener("click", openModal);
    modal.querySelectorAll("[data-channel-modal-close]").forEach(function (button) {
        button.addEventListener("click", closeModal);
    });
    document.addEventListener("keydown", function (event) {
        if (event.key === "Escape" && !modal.hidden) {
            closeModal();
        }
    });
})();
