"use strict";

(() => {
  const $ = id => document.getElementById(id);
  const {TraceChart, timeLabel, formatValue} = SiteChart;
  const names = {low: "持续偏低", high: "持续偏高", repeatLow: "反复最低", repeatHigh: "反复最高"};
  const integer = new Intl.NumberFormat("zh-CN");
  const chart = new TraceChart($("chart"), $("legend"), $("point-readout"));
  const pageSize = 25;
  const waitForPaint = () => new Promise(resolve => setTimeout(resolve, 0));
  let datasets = [], errors = [], groups = [], filtered = [], page = 0, selectedEvent = null, busy = false;
  let rules = readRules();

  function readRules() {
    return {
      threshold: $("threshold").valueAsNumber,
      durationMs: $("duration").valueAsNumber * 60000,
      gapMs: $("gap").valueAsNumber * 60000,
      frequency: $("frequency").valueAsNumber / 100,
      minSamples: $("samples").valueAsNumber,
    };
  }

  function setBusy(value) {
    busy = value;
    $("choose-folder").disabled = $("choose-files").disabled = value;
    $("run-rules").disabled = value || datasets.length === 0;
    for (const field of $("rules").querySelectorAll("input")) field.disabled = value;
  }

  function renderQuality() {
    const rows = [];
    for (const error of errors) rows.push(`${error.path}：${error.message}`);
    for (const dataset of datasets) {
      const issues = [];
      if (dataset.invalid) issues.push(`${dataset.invalid} 行时间无效`);
      if (dataset.duplicates) issues.push(`${dataset.duplicates} 个重复时间点，已保留最后一个`);
      if (dataset.gaps) issues.push(`${dataset.gaps} 个采样断点`);
      if (dataset.missing.length) issues.push(`${dataset.missing.length} 个测点字段缺失`);
      const source = dataset.sheet ? `${dataset.path} / ${dataset.sheet}` : dataset.path;
      rows.push(`${source} · ${integer.format(dataset.times.length)} 个采样${issues.length ? " · " + issues.join("、") : ""}`);
    }
    $("quality-list").replaceChildren(...rows.map(text => {
      const li = document.createElement("li");
      li.textContent = text;
      return li;
    }));
    $("quality").hidden = !rows.length;
  }

  function populateSites() {
    $("site").replaceChildren(...datasets.map((dataset, index) => {
      const option = document.createElement("option");
      option.value = index;
      option.textContent = dataset.label;
      option.title = dataset.path;
      return option;
    }));
    if (!datasets.length) $("site").append(new Option("等待导入"));
    $("site").disabled = $("cluster").disabled = $("metric").disabled = datasets.length === 0;
    $("chart-content").hidden = datasets.length === 0;
    $("chart-empty").hidden = datasets.length > 0;
    renderChart();
  }

  function renderChart(keepZoom = false) {
    const dataset = datasets[Number($("site").value)];
    if (!dataset) {
      $("source-note").textContent = "导入数据后可查看站点曲线，或从下方识别结果定位。";
      return;
    }
    const source = dataset.sheet ? `${dataset.path} / ${dataset.sheet}` : dataset.path;
    $("source-note").textContent = `${source} · ${integer.format(dataset.times.length)} 个采样`;
    chart.setData(dataset, $("cluster").value, $("metric").value, rules.gapMs, selectedEvent, keepZoom);
  }

  async function analyze() {
    const events = [];
    let total = 0, gaps = 0;
    for (const [index, dataset] of datasets.entries()) {
      const result = SiteAnalysis.analyzeDataset(dataset, rules);
      dataset.gaps = result.gaps;
      total += dataset.times.length;
      gaps += result.gaps;
      events.push(...result.events.map(event => ({...event, dataset: index})));
      if (index % 8 === 0) await waitForPaint();
    }
    groups = SiteAnalysis.groupEvents(events, datasets);
    $("data-count").textContent = integer.format(datasets.length);
    $("sample-count").textContent = integer.format(total);
    $("event-count").textContent = integer.format(groups.length);
    $("gap-count").textContent = integer.format(gaps);
    $("event-filter").disabled = $("event-search").disabled = groups.length === 0;
    page = 0;
    $("event-filter").value = "all";
    filterEvents();
    renderQuality();
  }

  async function loadFiles(inputFiles) {
    if (busy) return;
    const files = Array.from(inputFiles).filter(file => /\.(csv|xlsx)$/i.test(file.name) && !file.name.startsWith("~$"));
    if (!files.length) {
      $("import-status").textContent = "所选内容中没有 CSV 或 .xlsx 文件。";
      return;
    }
    setBusy(true);
    const progress = $("import-progress"), imported = [], failures = [];
    progress.hidden = false;
    progress.max = files.length;
    progress.value = 0;
    try {
      for (const [index, file] of files.entries()) {
        $("import-status").textContent = `正在读取 ${index + 1}/${files.length}：${file.name}`;
        await waitForPaint();
        try {
          const result = await SiteAnalysis.importFile(file);
          imported.push(...result.datasets);
          failures.push(...result.errors);
        } catch (error) {
          failures.push({path: file.webkitRelativePath || file.name, message: error.message});
        }
        progress.value = index + 1;
      }
      datasets = imported.sort((a, b) => a.label.localeCompare(b.label, "en", {numeric: true}));
      errors = failures;
      selectedEvent = null;
      $("event-search").value = "";
      $("import-status").textContent = "导入完成，正在运行识别规则…";
      populateSites();
      await analyze();
      $("import-status").textContent = `已导入 ${datasets.length} 个数据集${errors.length ? `，${errors.length} 项读取失败，详见下方明细` : ""}。`;
    } catch (error) {
      $("import-status").textContent = `分析未完成：${error.message}`;
    } finally {
      progress.hidden = true;
      setBusy(false);
    }
  }

  function cell(row, text, subtext) {
    const td = row.insertCell();
    td.textContent = text;
    if (subtext) {
      const small = document.createElement("small");
      small.textContent = subtext;
      td.append(small);
    }
    return td;
  }

  function position(event) {
    selectedEvent = event;
    $("site").value = event.dataset;
    $("cluster").value = event.cluster;
    $("metric").value = "voltage";
    renderChart();
    $("chart-heading").scrollIntoView({block: "start"});
    $("chart").focus({preventScroll: true});
  }

  function locateButton(event) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "定位";
    button.setAttribute("aria-label", `定位 ${datasets[event.dataset].label} ${event.cluster} 电池 ${event.cell} ${names[event.kind]} ${timeLabel(event.start)}`);
    button.addEventListener("click", () => position(event));
    return button;
  }

  function addOtherPeriods(periodCell, others) {
    if (!others.length) return;
    const detail = document.createElement("details");
    detail.className = "event-periods";
    const summary = document.createElement("summary");
    summary.textContent = `另有 ${integer.format(others.length)} 个时段`;
    detail.append(summary);
    detail.addEventListener("toggle", () => {
      if (!detail.open || detail.childElementCount > 1) return;
      const list = document.createElement("ul");
      const periods = others.slice().sort((a, b) => a.start - b.start);
      for (const period of periods) {
        const item = document.createElement("li");
        const dates = document.createElement("span");
        dates.textContent = `${timeLabel(period.start)} 至 ${timeLabel(period.end)}`;
        dates.title = datasets[period.dataset].path;
        item.append(dates, locateButton(period));
        list.append(item);
      }
      detail.append(list);
    });
    periodCell.append(detail);
  }

  function renderEvents() {
    $("events").replaceChildren();
    $("results-empty").hidden = filtered.length > 0;
    $("results-empty").textContent = !datasets.length
      ? "导入后将在这里显示命中的规则。"
      : groups.length ? "没有符合当前筛选条件的事件。" : "当前规则未识别到候选异常。";
    $("results-table").hidden = filtered.length === 0;
    $("export").disabled = filtered.length === 0;
    $("pagination").hidden = filtered.length <= pageSize;
    $("previous").disabled = page === 0;
    $("next").disabled = (page + 1) * pageSize >= filtered.length;
    $("page-status").textContent = `第 ${page + 1} / ${Math.ceil(filtered.length / pageSize)} 页`;
    let previousSite = null;
    let index = page * pageSize;
    for (const {event, others} of filtered.slice(page * pageSize, (page + 1) * pageSize)) {
      const row = $("events").insertRow();
      if (previousSite === null || event.dataset !== previousSite) row.className = "site-start";
      previousSite = event.dataset;
      cell(row, integer.format(++index)).className = "row-index";
      const dataset = datasets[event.dataset];
      cell(row, dataset.label).title = dataset.path;
      cell(row, names[event.kind]).className = "rule-tag";
      cell(row, `${event.cluster} / No.${event.cell}`);
      addOtherPeriods(cell(row, timeLabel(event.start), timeLabel(event.end)), others);
      cell(row, formatValue(event.peak));
      cell(row, integer.format(event.samples), event.ratio == null ? "" : `${(event.ratio * 100).toFixed(1)}%`);
      row.insertCell().append(locateButton(event));
    }
  }

  function filterEvents() {
    const kind = $("event-filter").value;
    const search = $("event-search").value.trim().toLowerCase();
    filtered = groups.filter(({event, others}) => {
      if (kind !== "all" && event.kind !== kind) return false;
      if (!search) return true;
      return String(event.cell) === search || `no.${event.cell}` === search
        || [event, ...others].some(period => datasets[period.dataset].label.toLowerCase().includes(search));
    });
    // 同一个站点的结果排在一起；站点内按电池簇、编号、规则、开始时间排列。
    const kindOrder = {low: 0, high: 1, repeatLow: 2, repeatHigh: 3};
    filtered.sort((a, b) => a.event.dataset - b.event.dataset
      || a.event.cluster.localeCompare(b.event.cluster)
      || a.event.cell - b.event.cell
      || kindOrder[a.event.kind] - kindOrder[b.event.kind]
      || a.event.start - b.event.start);
    page = 0;
    renderEvents();
  }

  function csvCell(value) {
    if (value == null) return "";
    if (typeof value === "number") return String(value);
    const text = /^[\s]*[=+\-@]|^[\t\r\n]/.test(value) ? "'" + value : value;
    return '"' + text.replaceAll('"', '""') + '"';
  }

  function exportEvents() {
    const header = ["站点数据", "源文件", "工作表", "电池簇", "电池编号", "规则", "开始时间（JST）", "结束时间（JST）",
      "最大偏差（原始单位）", "采样点数", "极值占比（%）", "偏差阈值", "持续分钟", "断点分钟", "占比阈值（%）", "最少点数"];
    const rows = filtered.flatMap(({event, others}) => [event, ...others]).map(event => {
      const source = datasets[event.dataset];
      return [source.label, source.path, source.sheet, event.cluster, event.cell, names[event.kind],
        timeLabel(event.start), timeLabel(event.end), event.peak, event.samples,
        event.ratio == null ? null : Number((event.ratio * 100).toFixed(2)),
        rules.threshold, rules.durationMs / 60000, rules.gapMs / 60000, rules.frequency * 100, rules.minSamples];
    });
    const text = [header, ...rows].map(row => row.map(csvCell).join(",")).join("\r\n");
    const url = URL.createObjectURL(new Blob(["\uFEFF" + text], {type: "text/csv;charset=utf-8"}));
    const download = document.createElement("a");
    download.href = url;
    download.download = "Hypercharger-analysis-results.csv";
    download.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  for (const [button, input] of [["choose-folder", "folder-input"], ["choose-files", "file-input"]]) {
    $(button).addEventListener("click", () => $(input).click());
    $(input).addEventListener("change", event => {
      loadFiles(event.target.files);
      event.target.value = "";
    });
  }
  $("rules").addEventListener("submit", async event => {
    event.preventDefault();
    if (busy || !datasets.length) return;
    rules = readRules();
    setBusy(true);
    $("import-status").textContent = "正在重新分析…";
    try {
      selectedEvent = null;
      await analyze();
      renderChart(true);
      $("import-status").textContent = `分析完成，识别 ${integer.format(groups.length)} 组候选异常。`;
    } finally {
      setBusy(false);
    }
  });
  for (const id of ["site", "cluster"]) $(id).addEventListener("change", () => {
    selectedEvent = null;
    renderChart();
  });
  $("metric").addEventListener("change", () => renderChart(true));
  $("zoom-in").addEventListener("click", () => chart.zoom(0.5));
  $("zoom-out").addEventListener("click", () => chart.zoom(2));
  $("zoom-reset").addEventListener("click", () => chart.reset());
  $("event-filter").addEventListener("change", filterEvents);
  $("event-search").addEventListener("input", filterEvents);
  $("previous").addEventListener("click", () => { page--; renderEvents(); });
  $("next").addEventListener("click", () => { page++; renderEvents(); });
  $("export").addEventListener("click", exportEvents);
})();
