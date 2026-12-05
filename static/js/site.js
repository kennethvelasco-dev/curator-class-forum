"use strict";

document.addEventListener("DOMContentLoaded", () => {
    const center = document.querySelector("[data-notification-center]");
    if (!center) {
        return;
    }

    const toggle = center.querySelector("[data-notification-toggle]");
    const dropdown = center.querySelector("[data-notification-dropdown]");
    const badge = center.querySelector("[data-notification-badge]");
    const countLabel = center.querySelector("[data-notification-count-label]");
    const menu = center.querySelector("[data-notification-menu]");
    const summaryUrl = center.dataset.summaryUrl;
    const entryTemplate = center.querySelector(
        "[data-notification-entry-template]",
    );
    const unavailableTemplate = center.querySelector(
        "[data-notification-unavailable-template]",
    );
    const emptyTemplate = center.querySelector(
        "[data-notification-empty-template]",
    );
    const errorMessage = center.querySelector("[data-notification-error]");

    function updateCount(count) {
        const unreadCount = Number.isFinite(count)
            ? Math.max(0, Math.floor(count))
            : 0;
        badge.textContent = unreadCount > 99
            ? "99+"
            : String(unreadCount);
        badge.hidden = unreadCount === 0;
        const label = unreadCount === 0
            ? "No unread notifications"
            : `${unreadCount} unread notification${unreadCount === 1 ? "" : "s"}`;
        countLabel.textContent = label;
        toggle.setAttribute(
            "aria-label",
            unreadCount === 0
                ? "Notifications"
                : `Notifications, ${unreadCount} unread`,
        );
    }

    function notificationElement(item) {
        if (!item.target_available) {
            const fragment = unavailableTemplate.content.cloneNode(true);
            const entry = fragment.querySelector(".notification-entry");
            const form = fragment.querySelector("form");
            const button = fragment.querySelector("[data-notification-action]");

            entry.classList.toggle("notification-entry--unread", !item.is_read);
            form.action = item.mark_read_url;
            form.hidden = item.is_read;
            button.textContent = "Mark as read";
            fragment.querySelector("[data-notification-message]").textContent =
                item.message;
            button.setAttribute(
                "aria-label",
                `Mark notification as read: ${item.message}`,
            );
            return fragment;
        }

        const fragment = entryTemplate.content.cloneNode(true);
        const entry = fragment.querySelector(".notification-entry");
        const form = fragment.querySelector("form");
        const button = fragment.querySelector("[data-notification-action]");
        const time = fragment.querySelector("[data-notification-time]");
        entry.classList.toggle("notification-entry--unread", !item.is_read);
        form.action = item.open_url;
        button.querySelector("[data-notification-message]").textContent =
            item.message;
        button.querySelector("[data-notification-state]").textContent =
            item.is_read ? "Read" : "Unread";
        button.setAttribute(
            "aria-label",
            `${item.is_read ? "Read" : "Unread"} notification: ${item.message}. ${item.timestamp}`,
        );
        time.textContent = item.timestamp;
        time.dateTime = item.timestamp_iso;
        return fragment;
    }

    function updateMenu(items) {
        menu.replaceChildren();
        if (!items.length) {
            menu.appendChild(emptyTemplate.content.cloneNode(true));
            return;
        }
        items.forEach((item) => menu.appendChild(notificationElement(item)));
    }

    function openDropdown(focusEdge) {
        dropdown.hidden = false;
        toggle.setAttribute("aria-expanded", "true");
        if (focusEdge) {
            const actions = dropdown.querySelectorAll(
                "[data-notification-action]:not(:disabled), .notification-history-link",
            );
            if (actions.length) {
                actions[focusEdge === "last" ? actions.length - 1 : 0].focus();
            }
        }
    }

    function closeDropdown(returnFocus) {
        dropdown.hidden = true;
        toggle.setAttribute("aria-expanded", "false");
        if (returnFocus) {
            toggle.focus();
        }
    }

    toggle.addEventListener("click", () => {
        if (dropdown.hidden) {
            openDropdown();
        } else {
            closeDropdown(false);
        }
    });

    center.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && !dropdown.hidden) {
            event.preventDefault();
            closeDropdown(true);
            return;
        }

        if (
            event.target === toggle
            && (event.key === "ArrowDown" || event.key === "ArrowUp")
        ) {
            event.preventDefault();
            openDropdown(event.key === "ArrowUp" ? "last" : "first");
            return;
        }

        if (
            (event.key === "ArrowDown" || event.key === "ArrowUp")
            && event.target.matches(
                "[data-notification-action]:not(:disabled), .notification-history-link",
            )
        ) {
            event.preventDefault();
            const actions = Array.from(
                dropdown.querySelectorAll(
                    "[data-notification-action]:not(:disabled), .notification-history-link",
                ),
            );
            const currentIndex = actions.indexOf(event.target);
            const offset = event.key === "ArrowDown" ? 1 : -1;
            actions[(currentIndex + offset + actions.length) % actions.length]
                .focus();
        }
    });

    center.addEventListener("focusout", () => {
        window.setTimeout(() => {
            if (!center.contains(document.activeElement)) {
                closeDropdown(false);
            }
        }, 0);
    });

    document.addEventListener("click", (event) => {
        if (!center.contains(event.target) && !dropdown.hidden) {
            closeDropdown(false);
        }
    });

    async function refreshNotifications() {
        try {
            const response = await fetch(summaryUrl, {
                credentials: "same-origin",
                headers: { Accept: "application/json" },
                cache: "no-store",
            });
            if (!response.ok || response.redirected) {
                throw new Error("Notification refresh failed.");
            }
            const data = await response.json();
            if (
                !Number.isInteger(data.unread_count)
                || !Array.isArray(data.items)
            ) {
                throw new Error("Notification refresh returned invalid data.");
            }
            updateCount(data.unread_count);
            updateMenu(data.items);
            errorMessage.textContent = "";
        } catch {
            errorMessage.textContent =
                "Notifications could not be refreshed. Reload the page to try again.";
        } finally {
            window.setTimeout(refreshNotifications, 30000);
        }
    }

    refreshNotifications();
});
