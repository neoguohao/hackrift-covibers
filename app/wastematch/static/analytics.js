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
    const weekly = document.querySelector("#weekly-chart-data");
    const comparisonColors = ["#875122", "#658778", "#1c4937"];
    try {
        if (weekly) {
            for (const [id, , unit, rows] of JSON.parse(weekly.textContent)) {
                const labels = rows.map(([label]) => label);
                const values = rows.map(([, value]) => value);
                const colors = rows.length === 2 ? ["#875122", "#1c4937"] : comparisonColors;
                drawChart(document.getElementById(id), labels, values, unit, colors);
            }
        } else {
            const data = JSON.parse(document.querySelector("#analytics-data").textContent);
            drawChart(document.querySelector("#cost-chart"), ["Separate", "Pooled"],
                data.costs, "SGD", ["#875122", "#1c4937"]);
            drawChart(document.querySelector("#outlets-chart"), data.outlets, data.quantities, "kg", "#1c4937");
        }
        document.querySelector("#chart-status").hidden = true;
    } catch {
        for (const panel of document.querySelectorAll(".analytics-chart")) {
            panel.hidden = true;
        }
    }
}
