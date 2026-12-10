const photo = document.querySelector("#photo");
const preview = document.querySelector("#photo-preview");
const placeholder = document.querySelector("#preview-placeholder");
const label = document.querySelector("#preview-label");
const uploadField = document.querySelector("#upload-field");
const choices = document.querySelectorAll('input[name="photo_source"]');
let previewUrl;

function updatePreview() {
    const useSample = document.querySelector('input[name="photo_source"]:checked').value === "sample";
    const file = photo.files[0];
    if (previewUrl) {
        URL.revokeObjectURL(previewUrl);
        previewUrl = undefined;
    }

    uploadField.hidden = useSample;
    photo.disabled = useSample;
    label.textContent = useSample ? "Sample photo" : "Photo preview";
    preview.hidden = !useSample && !file;
    placeholder.hidden = useSample || Boolean(file);

    if (useSample) {
        preview.src = preview.dataset.sampleSrc;
        preview.alt = "Produce gathered in a kitchen crate";
    } else if (file) {
        previewUrl = URL.createObjectURL(file);
        preview.src = previewUrl;
        preview.alt = "Selected waste photo";
    } else {
        preview.removeAttribute("src");
    }
}

photo.addEventListener("change", updatePreview);
choices.forEach(choice => choice.addEventListener("change", updatePreview));
updatePreview();
