for (const button of document.querySelectorAll(".password-toggle")) {
    const input = document.getElementById(button.getAttribute("aria-controls"));

    button.addEventListener("click", () => {
        const showPassword = input.type === "password";
        const action = showPassword ? "Hide" : "Show";

        input.type = showPassword ? "text" : "password";
        button.textContent = action;
        button.setAttribute("aria-label", `${action} ${button.dataset.fieldLabel}`);
    });

    button.hidden = false;
}
