"use strict";

(() => {
  const hour = 3600000;
  const minute = 60000;
  const voltage = [
    ["min", "最低 V1", "#72bfff", []], ["min2", "最低 V2", "#83dfcf", [6, 4]], ["min3", "最低 V3", "#a6a8ff", [2, 3]],
    ["max", "最高 V1", "#ffb887", []], ["max2", "最高 V2", "#ff9eb7", [6, 4]], ["max3", "最高 V3", "#e9d086", [2, 3]],
  ];
  const temperature = [["tempMin", "最低温", "#72bfff", []], ["tempMax", "最高温", "#ffb887", [6, 4]]];
  const current = ["current", "电流", "#92deb0", []];
  const formatValue = value => Number.isFinite(value) ? String(Number(value.toFixed(2))) : "—";
  const timeLabel = time => new Date(time + 9 * hour).toISOString().slice(0, 16).replace("T", " ");

  function lowerBound(times, target) {
    let low = 0, high = times.length;
    while (low < high) {
      const middle = (low + high) >>> 1;
      if (times[middle] < target) low = middle + 1;
      else high = middle;
    }
    return low;
  }

  function rangeFor(dataset) {
    const times = dataset.times;
    return times.length > 1 ? [times[0], times[times.length - 1]] : [times[0] - minute, times[0] + minute];
  }

  class TraceChart {
    constructor(canvas, legend, readout) {
      this.canvas = canvas;
      this.legend = legend;
      this.readout = readout;
      this.buffer = document.createElement("canvas");
      this.resize = new ResizeObserver(() => this.draw());
      this.resize.observe(canvas);
      canvas.addEventListener("pointermove", event => this.pointAt(event.offsetX));
      canvas.addEventListener("pointerleave", () => {
        if (this.drag == null) this.clearPoint();
      });
      canvas.addEventListener("pointerdown", event => {
        if (!this.plot || event.pointerType === "touch" || event.button !== 0) return;
        this.drag = event.offsetX;
        canvas.setPointerCapture(event.pointerId);
      });
      canvas.addEventListener("pointerup", event => {
        if (this.drag == null) return;
        const start = this.drag;
        this.drag = null;
        if (Math.abs(event.offsetX - start) >= 10) this.setRange(this.toTime(start), this.toTime(event.offsetX));
        else this.pointAt(event.offsetX);
      });
      canvas.addEventListener("pointercancel", () => { this.drag = null; this.clearPoint(); });
      canvas.addEventListener("keydown", event => {
        if (!this.dataset || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const times = this.dataset.times;
        const first = Math.min(times.length - 1, lowerBound(times, this.domain[0]));
        const last = Math.max(first, lowerBound(times, this.domain[1] + 1) - 1);
        const move = event.key === "ArrowLeft" ? -1 : 1;
        const next = (this.hover ?? first) + move;
        this.hover = event.key === "Home" ? first : event.key === "End" ? last : Math.max(first, Math.min(last, next));
        this.pointer = this.toX(times[this.hover]);
        this.paint();
      });
    }

    setData(dataset, cluster, metric, gapMs, event = null, keepZoom = false) {
      const keep = keepZoom && this.dataset === dataset;
      this.dataset = dataset;
      this.cluster = cluster;
      this.metric = metric;
      this.gapMs = gapMs;
      this.event = event;
      this.full = rangeFor(dataset);
      if (!keep) this.domain = [...this.full];
      const types = metric === "temp" ? temperature : voltage;
      this.series = types.map(([key, ...properties]) => [cluster + key, ...properties])
        .filter(([key]) => dataset.values[key]);
      this.legend.replaceChildren();
      for (const [, label, color, dash] of [...this.series, ...(dataset.values.current ? [current] : [])]) {
        const item = document.createElement("span");
        const line = document.createElement("i");
        line.style.borderColor = color;
        line.style.borderTopStyle = dash.length ? dash[0] === 2 ? "dotted" : "dashed" : "solid";
        item.append(line, document.createTextNode(label));
        this.legend.append(item);
      }
      if (event && !keepZoom) {
        const padding = Math.max(15 * minute, (event.end - event.start) * 0.1);
        this.setRange(event.start - padding, event.end + padding);
      } else {
        this.clearPoint();
        this.draw();
      }
    }

    setRange(a, b) {
      const span = Math.min(this.full[1] - this.full[0], Math.max(2 * minute, Math.abs(b - a)));
      const center = (a + b) / 2;
      const left = Math.max(this.full[0], Math.min(this.full[1] - span, center - span / 2));
      this.domain = [left, left + span];
      this.clearPoint();
      this.draw();
    }

    zoom(factor) {
      if (!this.dataset) return;
      const [a, b] = this.domain, middle = (a + b) / 2, half = (b - a) * factor / 2;
      this.setRange(middle - half, middle + half);
    }

    reset() {
      if (this.full) this.setRange(...this.full);
    }

    toX(time) {
      const {left, right} = this.plot;
      return left + (time - this.domain[0]) / (this.domain[1] - this.domain[0]) * (right - left);
    }

    toTime(x) {
      const {left, right} = this.plot;
      return this.domain[0] + (Math.max(left, Math.min(right, x)) - left) / (right - left) * (this.domain[1] - this.domain[0]);
    }

    pointAt(x) {
      if (!this.plot || !this.dataset) return;
      const times = this.dataset.times;
      const time = this.toTime(x);
      const after = lowerBound(times, time);
      this.hover = after === 0 ? 0 : after === times.length || time - times[after - 1] <= times[after] - time ? after - 1 : after;
      this.pointer = x;
      if (this.frameRequest == null) this.frameRequest = requestAnimationFrame(() => {
        this.frameRequest = null;
        this.paint();
      });
    }

    clearPoint() {
      this.hover = null;
      this.pointer = null;
      this.paint();
    }

    draw() {
      if (!this.dataset || !this.canvas.clientWidth || !this.canvas.clientHeight) return;
      const width = this.canvas.clientWidth, height = this.canvas.clientHeight;
      const ratio = Math.min(2, window.devicePixelRatio || 1);
      this.canvas.width = this.buffer.width = Math.round(width * ratio);
      this.canvas.height = this.buffer.height = Math.round(height * ratio);
      const ctx = this.buffer.getContext("2d");
      ctx.scale(ratio, ratio);
      this.ratio = ratio;
      const left = 49, right = width - 16, lower = height - 27, middle = Math.round(height * 0.63);
      this.plot = {left, right, top: 24, bottom: lower};
      const times = this.dataset.times;
      const first = Math.max(0, lowerBound(times, this.domain[0]) - 1);
      const last = Math.min(times.length, lowerBound(times, this.domain[1] + 1) + 1);
      this.drawPanel(ctx, this.series, 24, middle, this.metric === "temp" ? "温度（原始值）" : "单体电压（原始值）", first, last);
      this.drawPanel(ctx, this.dataset.values.current ? [current] : [], middle + 29, lower, "电流（原始值）", first, last);
      ctx.font = "11px 'Segoe UI', sans-serif";
      ctx.fillStyle = "#a9b9ce";
      const ticks = width > 680 ? 5 : width > 410 ? 3 : 2;
      for (let tick = 0; tick <= ticks; tick++) {
        ctx.textAlign = tick === 0 ? "left" : tick === ticks ? "right" : "center";
        const x = left + (right - left) * tick / ticks;
        const label = timeLabel(this.toTime(x)).slice(5);
        ctx.fillText(label, x, height - 9);
      }
      this.paint();
    }

    drawPanel(ctx, series, top, bottom, title, first, last) {
      const {left, right} = this.plot, {times, values} = this.dataset;
      let min = Infinity, max = -Infinity;
      for (const [key] of series) {
        const points = values[key];
        for (let i = first; i < last; i++) {
          const value = points[i];
          if (Number.isFinite(value) && times[i] >= this.domain[0] && times[i] <= this.domain[1]) {
            min = Math.min(min, value);
            max = Math.max(max, value);
          }
        }
      }
      ctx.font = "11px 'Segoe UI', sans-serif";
      ctx.fillStyle = "#a9b9ce";
      ctx.textAlign = "left";
      ctx.fillText(title, left, top - 8);
      if (!Number.isFinite(min)) {
        ctx.fillText("此时间范围没有可用数据。", left, (top + bottom) / 2);
        return;
      }
      const pad = Math.max(0.5, (max - min) * 0.06);
      min -= pad;
      max += pad;
      const yFor = value => bottom - (value - min) / (max - min) * (bottom - top);
      for (let step = 0; step <= 3; step++) {
        const y = top + (bottom - top) * step / 3;
        ctx.strokeStyle = "#263549";
        ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(right, y); ctx.stroke();
        ctx.textAlign = "right";
        ctx.fillText(formatValue(max - (max - min) * step / 3), left - 7, y + 4);
      }
      ctx.save();
      ctx.beginPath(); ctx.rect(left, top, right - left, bottom - top); ctx.clip();
      if (this.event) {
        const a = this.toX(this.event.start), b = this.toX(this.event.end);
        ctx.fillStyle = "#ffbe7820";
        ctx.fillRect(a, top, Math.max(2, b - a), bottom - top);
      }
      for (const [key, , color, dash] of series) {
        const points = values[key];
        ctx.strokeStyle = color;
        ctx.fillStyle = color;
        ctx.lineWidth = 1.35;
        ctx.setLineDash(dash);
        ctx.beginPath();
        let bucket = null, previous = null, line = false;
        const flush = () => {
          if (!bucket) return;
          const selected = [...new Set([bucket.start, bucket.min, bucket.max, bucket.end])].sort((a,b) => a-b);
          for (const index of selected) {
            const x = this.toX(times[index]), y = yFor(points[index]);
            if (line) ctx.lineTo(x, y);
            else {
              ctx.moveTo(x, y);
              ctx.lineTo(x + 0.65, y);
              line = true;
            }
          }
          bucket = null;
        };
        for (let i = first; i < last; i++) {
          if (!Number.isFinite(points[i]) || (previous != null && times[i] - times[previous] > this.gapMs)) {
            flush();
            line = false;
          }
          if (!Number.isFinite(points[i])) { previous = null; continue; }
          const pixel = Math.floor(this.toX(times[i]));
          if (!bucket || pixel !== bucket.pixel) {
            flush();
            bucket = {pixel, start: i, end: i, min: i, max: i};
          } else {
            bucket.end = i;
            if (points[i] < points[bucket.min]) bucket.min = i;
            if (points[i] > points[bucket.max]) bucket.max = i;
          }
          previous = i;
        }
        flush();
        ctx.stroke();
      }
      ctx.restore();
    }

    paint() {
      if (!this.plot || !this.ratio || !this.dataset) return;
      const ctx = this.canvas.getContext("2d");
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
      ctx.drawImage(this.buffer, 0, 0);
      ctx.scale(this.ratio, this.ratio);
      const {left, right, top, bottom} = this.plot;
      if (this.hover == null) {
        this.readout.textContent = `${timeLabel(this.domain[0])} 至 ${timeLabel(this.domain[1])} JST · 拖动缩放，方向键查看采样。`;
        return;
      }
      const i = this.hover, {times, values} = this.dataset;
      const x = this.toX(times[i]);
      if (this.drag != null) {
        ctx.fillStyle = "#9bd3ff2e";
        ctx.fillRect(Math.max(left, Math.min(this.drag, this.pointer)), top,
          Math.max(0, Math.min(right, Math.max(this.drag, this.pointer)) - Math.max(left, Math.min(this.drag, this.pointer))), bottom - top);
      }
      if (x >= left && x <= right) {
        ctx.strokeStyle = "#d5e2f4";
        ctx.setLineDash([3, 5]);
        ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, bottom); ctx.stroke();
      }
      const valuesAtPoint = this.series.map(([key, name]) => `${name} ${formatValue(values[key][i])}`);
      if (values.current) valuesAtPoint.push(`电流 ${formatValue(values.current[i])}`);
      const low = values[this.cluster + "minId"]?.[i], high = values[this.cluster + "maxId"]?.[i];
      if (Number.isFinite(low) && low > 0) valuesAtPoint.push(`最低编号 ${low}`);
      if (Number.isFinite(high) && high > 0) valuesAtPoint.push(`最高编号 ${high}`);
      this.readout.textContent = `${timeLabel(times[i])} JST · ${valuesAtPoint.join(" · ")}`;
    }
  }

  window.SiteChart = {TraceChart, timeLabel, formatValue};
})();
