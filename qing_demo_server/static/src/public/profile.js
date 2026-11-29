function applyProfile(select) {
    const option = select.selectedOptions[0];
    const form = select.closest("form");
    for (const [field, value] of [
        ["lang", option.dataset.language],
        ["country_code", option.dataset.country],
    ]) {
        const input = form.elements[field];
        if (value && input) {
            const matching = Array.from(input.options).find(
                (item) => item.value.toLowerCase() === value.toLowerCase()
            );
            if (matching) {
                input.value = matching.value;
            }
        }
    }
    if (option.value === "qing_formal_intl" && form.elements.country_code?.value.toLowerCase() === "cn") {
        form.elements.country_code.value = "";
    }
}

document.addEventListener("change", (event) => {
    if (event.target.name === "demo_profile") {
        applyProfile(event.target);
    }
});

for (const select of document.querySelectorAll('select[name="demo_profile"]')) {
    applyProfile(select);
}
