const zone = document.querySelector('.selection select[name="zone"]');
const quantity = zone.form.elements.qty;

function updateQuantities() {
  const available = Number(zone.selectedOptions[0].dataset.available || 0);
  for (const option of quantity.options) {
    option.disabled = Number(option.value) > available;
  }
  if (Number(quantity.value) > available) {
    quantity.selectedIndex = 0;
  }
  quantity.disabled = available === 0;
}

zone.addEventListener("change", updateQuantities);
updateQuantities();
