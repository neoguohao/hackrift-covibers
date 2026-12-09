function drawChart(canvas, labels, values, unit, colors) {
    const panel = canvas.parentElement;
    panel.hidden = false;
    new Chart(canvas, {
        type: "bar",
        data: {
            labels,
            datasets: [{label: unit, data: values, backgroundColor: colors, borderRadius: 4}],
        },
        options: {
            indexAxis: "y",
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            plugins: {legend: {display: false}},
            scales: {x: {beginAtZero: true, title: {display: true, text: unit}}},
        },
    });
}

if (window.Chart) {
    const data = JSON.parse(document.querySelector("#analytics-data").textContent);
    const costs = document.querySelector("#cost-chart");
    const outlets = document.querySelector("#outlets-chart");
    try {
        drawChart(costs, ["Separate", "Pooled"], data.costs, "SGD", ["#875122", "#1c4937"]);
        drawChart(outlets, data.outlets, data.quantities, "kg", "#1c4937");
        document.querySelector("#chart-status").hidden = true;
    } catch {
        costs.parentElement.hidden = true;
        outlets.parentElement.hidden = true;
    }
}
