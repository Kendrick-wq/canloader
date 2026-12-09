"use strict";

(() => {
  const clusters = ["C1", "C2"];
  const directions = [
    {kind: "low", value: "min", reference: "min2", id: "minId", sign: -1},
    {kind: "high", value: "max", reference: "max2", id: "maxId", sign: 1},
  ];
  const aliases = Object.fromEntries([["current", "BESS1_BESS_Curr"], ...clusters.flatMap(cluster => [
    ["min", "MinCellV"], ["min2", "MinCellV2"], ["min3", "MinCellV3"],
    ["max", "MxCellV"], ["max2", "MxCellV2"], ["max3", "MxCellV3"],
    ["tempMin", "MinTCell"], ["tempMax", "MxTCell"],
  ].map(([key, name]) => [cluster + key, `BESS1_${cluster}${name}`]).concat([
    [cluster + "minId", `BESS2_${cluster}MinVoltBattNo`],
    [cluster + "maxId", `BESS2_${cluster}MaxVoltBattNo`],
  ]))]);

  function* csvRows(text) {
    let row = [], start = 0, index = 0;
    while (index < text.length) {
      let field;
      if (text[index] === '"') {
        const parts = [];
        start = ++index;
        for (;;) {
          const quote = text.indexOf('"', index);
          if (quote < 0) throw new Error("CSV 有未闭合的引号。");
          parts.push(text.slice(start, quote));
          index = quote + 1;
          if (text[index] !== '"') break;
          parts.push('"');
          start = ++index;
        }
        field = parts.join("");
        while (text[index] === " " || text[index] === "\t") index++;
      } else {
        start = index;
        while (index < text.length && text[index] !== "," && text[index] !== "\n" && text[index] !== "\r") index++;
        field = text.slice(start, index);
      }
      row.push(field);
      const delimiter = text[index++];
      if (delimiter === ",") {
        if (index === text.length) row.push("");
        continue;
      }
      if (delimiter === "\r" && text[index] === "\n") index++;
      yield row;
      row = [];
    }
    if (row.length) yield row;
  }

  function number(value) {
    return value == null || (typeof value === "string" && !value.trim()) ? NaN : Number(value);
  }

  function timestamp(value) {
    if (value instanceof Date) return value.getTime();
    if (typeof value === "number" && value > 20000 && value < 100000) {
      return Math.round((value - 25569) * 86400000);
    }
    if (typeof value !== "string" || !value.trim()) return NaN;
    const normalized = value.trim().replace(" ", "T");
    return Date.parse(/(?:z|[+-]\d{2}:?\d{2})$/i.test(normalized) ? normalized : normalized + "Z");
  }

  function sourceLabel(filename) {
    return filename.replace(/\.(xlsx|csv)$/i, "").replace(/[_ -]\d{8}$/, "").replaceAll("_", " ");
  }

  function parseRows(rows, metadata) {
    let mapping, keys, timeIndex, invalid = 0, previous = -Infinity, sorted = true;
    const time = [], values = {};
    for (const row of rows) {
      if (!mapping) {
        const headings = row.map(field => String(field ?? "").trim().replace(/^\uFEFF/, "").toLowerCase());
        timeIndex = headings.indexOf("_time");
        if (timeIndex < 0) continue;
        mapping = Object.entries(aliases).map(([key, field]) => [key, headings.indexOf(field.toLowerCase())]);
        keys = mapping.filter(([, index]) => index >= 0);
        if (!keys.length) throw new Error("找到了时间列，但未找到受支持的 BESS 测点。");
        for (const [key] of keys) values[key] = [];
        continue;
      }
      if (!row.some(value => value != null && value !== "")) continue;
      const point = timestamp(row[timeIndex]);
      if (!Number.isFinite(point)) {
        invalid++;
        continue;
      }
      if (point <= previous) sorted = false;
      previous = point;
      time.push(point);
      for (const [key, index] of keys) values[key].push(number(row[index]));
    }
    if (!mapping || !time.length) throw new Error("未找到带 _time 列的有效采样。");
    const order = sorted ? null : Array.from(time.keys()).sort((a, b) => time[a] - time[b])
      .filter((index, i, all) => i === all.length - 1 || time[index] !== time[all[i + 1]]);
    const times = order ? Float64Array.from(order, i => time[i]) : Float64Array.from(time);
    return {
      ...metadata, times,
      values: Object.fromEntries(Object.entries(values).map(([key, series]) => [
        key, order ? Float32Array.from(order, i => series[i]) : Float32Array.from(series),
      ])),
      invalid, duplicates: time.length - times.length,
      missing: mapping.filter(([, index]) => index < 0).map(([key]) => key),
    };
  }

  async function importFile(file) {
    const path = file.webkitRelativePath || file.name;
    const metadata = {path, label: sourceLabel(file.name)};
    if (/\.csv$/i.test(file.name)) return {datasets: [parseRows(csvRows(await file.text()), metadata)], errors: []};
    if (typeof XLSX === "undefined") throw new Error("Excel 解析库缺失，请完整解压工具。");
    const workbook = XLSX.read(await file.arrayBuffer(), {type: "array", dense: true, cellHTML: false, cellText: false});
    const datasets = [], errors = [];
    for (const sheet of workbook.SheetNames) {
      try {
        const rows = XLSX.utils.sheet_to_json(workbook.Sheets[sheet], {header: 1, defval: null, raw: true, blankrows: false});
        datasets.push(parseRows(rows, {...metadata, sheet,
          label: workbook.SheetNames.length > 1 ? `${metadata.label} / ${sheet}` : metadata.label}));
      } catch (error) {
        errors.push({path: `${path} / ${sheet}`, message: error.message});
      }
    }
    return {datasets, errors};
  }

  function analyzeDataset(dataset, rules) {
    const events = [], {times, values} = dataset;
    let gaps = 0;
    for (let i = 1; i < times.length; i++) if (times[i] - times[i - 1] > rules.gapMs) gaps++;
    for (const cluster of clusters) {
      for (const {kind, value, reference, id, sign} of directions) {
        const extremes = values[cluster + value], baseline = values[cluster + reference], ids = values[cluster + id];
        if (!ids) continue;
        let run = null, validIds = 0;
        const counts = new Map();
        const commit = () => {
          if (run && run.end - run.start >= rules.durationMs && run.samples >= 2) events.push(run);
          run = null;
        };
        for (let i = 0; i < times.length; i++) {
          const cell = ids[i], observed = Number.isInteger(cell) && cell > 0;
          const gap = sign * ((extremes?.[i] ?? NaN) - (baseline?.[i] ?? NaN));
          const time = times[i];
          if (observed) {
            validIds++;
            if (!counts.has(cell)) counts.set(cell, {samples: 0, start: time, end: time, peak: null});
            const count = counts.get(cell);
            count.samples++;
            count.end = time;
            if (Number.isFinite(gap)) count.peak = Math.max(count.peak ?? -Infinity, gap);
          }
          if (!observed || !Number.isFinite(gap) || gap < rules.threshold) {
            commit();
            continue;
          }
          if (run && (run.cell !== cell || time - run.end > rules.gapMs)) commit();
          if (!run) run = {kind, cluster, cell, start: time, end: time, samples: 0, peak: gap};
          run.samples++;
          run.end = time;
          run.peak = Math.max(run.peak, gap);
        }
        commit();
        for (const [cell, count] of counts) {
          const ratio = count.samples / validIds;
          if (count.samples >= rules.minSamples && ratio >= rules.frequency) {
            events.push({...count, kind: kind === "low" ? "repeatLow" : "repeatHigh", cluster, cell, ratio});
          }
        }
      }
    }
    return {events, gaps};
  }

  function groupEvents(events, datasets) {
    const sites = datasets.map(dataset => dataset.label.normalize("NFKC").toLowerCase()
      .replace(/\s+/g, " ").trim().replace(/^0+(?=\d)/, ""));
    const ranked = events.slice().sort((a, b) => Number(a.ratio != null) - Number(b.ratio != null)
      || (b.peak ?? -Infinity) - (a.peak ?? -Infinity) || a.dataset - b.dataset || a.start - b.start);
    const groups = new Map();
    for (const event of ranked) {
      const key = JSON.stringify([sites[event.dataset], event.cluster, event.kind, event.cell]);
      if (!groups.has(key)) groups.set(key, {event, others: []});
      else groups.get(key).others.push(event);
    }
    const list = Array.from(groups.values());
    // 同一站点、同一簇、同一编号上，持续类与反复类时段重合时只保留持续类。
    const continuous = new Map();
    for (const group of list) {
      const {kind, cluster, cell} = group.event;
      if (kind !== "low" && kind !== "high") continue;
      const key = JSON.stringify([sites[group.event.dataset], cluster, kind, cell]);
      if (!continuous.has(key)) continuous.set(key, []);
      continuous.get(key).push(...[group.event, ...group.others]);
    }
    const overlap = (a, b) => a.start <= b.end && b.start <= a.end;
    return list.filter(group => {
      const {kind, cluster, cell} = group.event;
      if (kind !== "repeatLow" && kind !== "repeatHigh") return true;
      const periods = continuous.get(JSON.stringify([
        sites[group.event.dataset], cluster, kind === "repeatLow" ? "low" : "high", cell,
      ]));
      if (!periods) return true;
      const own = [group.event, ...group.others];
      return !own.some(period => periods.some(other => overlap(period, other)));
    });
  }

  globalThis.SiteAnalysis = {csvRows, parseRows, importFile, analyzeDataset, groupEvents};
})();
