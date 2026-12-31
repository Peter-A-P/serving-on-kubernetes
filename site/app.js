/* The page's charts, drawn from data.json and nothing else.
 *
 * data.json is written by `ballast site` from the README's own tables and the committed
 * records. No framework and no charting library: SVG through the DOM API, so the content
 * security policy can forbid inline scripts and styles. Colours live in style.css. Text from
 * data reaches the page only through textContent.
 *
 * Every chart is drawn at the width it is shown at and drawn again when that changes, and
 * every chart has its numbers in a table under it.
 */
"use strict";

(function () {
  var NS = "http://www.w3.org/2000/svg";
  var charts = [];

  /* Helpers -------------------------------------------------------------------- */

  function make(node, attrs, text) {
    for (var key in attrs || {}) { node.setAttribute(key, String(attrs[key])); }
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    return node;
  }
  function el(tag, attrs, text) { return make(document.createElement(tag), attrs, text); }
  function svg(tag, attrs, text) { return make(document.createElementNS(NS, tag), attrs, text); }
  function byId(id) { return document.getElementById(id); }
  function clear(node) { while (node.firstChild) { node.removeChild(node.firstChild); } return node; }

  function percent(v, digits) { return (v * 100).toFixed(digits || 0) + "%"; }
  function points(v, digits) { return v.toFixed(digits === undefined ? 0 : digits) + "%"; }
  function dollars(v) { return "US$" + v.toFixed(2); }
  function count(v) { return Math.round(v).toLocaleString("en-CA"); }
  function plain(v) { return String(Number(v.toPrecision(3))); }

  function scale(d0, d1, r0, r1) { return function (v) { return r0 + (v - d0) / (d1 - d0) * (r1 - r0); }; }
  function logScale(d0, d1, r0, r1) {
    var inner = scale(Math.log(d0), Math.log(d1), r0, r1);
    return function (v) { return inner(Math.log(v)); };
  }

  /* A chart: `draw(root, width)` adds the marks and returns the height. */
  function chart(id, title, draw) {
    var box = byId(id);
    var paint = function () {
      var width = Math.max(280, Math.round(box.clientWidth));
      var root = svg("svg", { role: "img", "aria-label": title });
      var height = draw(root, width);
      root.setAttribute("viewBox", "0 0 " + width + " " + height);
      clear(box).appendChild(root);
    };
    charts.push({ box: box, width: 0, paint: paint });
    return paint;
  }

  function repaint() {
    charts.forEach(function (c) {
      var width = c.box.clientWidth;
      if (width !== c.width) { c.width = width; c.paint(); }
    });
  }

  function legend(id, items) {
    var node = clear(byId(id));
    items.forEach(function (item) {
      var entry = el("span", { "class": "legend-item" });
      entry.appendChild(el("span", { "class": "swatch solid " + item[0], "aria-hidden": "true" }));
      entry.appendChild(document.createTextNode(item[1]));
      node.appendChild(entry);
    });
  }

  /* An area a reader can point at, tab to or tap, larger than the mark it stands for. */
  function hit(root, x, y, w, h, readout, text) {
    var area = svg("rect", { x: x, y: y, width: Math.max(w, 1), height: h, "class": "hit", tabindex: "0", "aria-label": text });
    var show = function () { byId(readout).textContent = text; };
    ["mouseenter", "focus", "click"].forEach(function (kind) { area.addEventListener(kind, show); });
    root.appendChild(area);
  }

  function numbers(id, head, body) {
    var box = clear(byId(id));
    box.appendChild(el("summary", null, "The numbers in this chart"));
    var wrap = el("div", { "class": "table-wrap" }), table = el("table"), top = el("tr"), rows = el("tbody"), thead = el("thead");
    head.forEach(function (h, i) { top.appendChild(el("th", i ? { "class": "num" } : null, h)); });
    thead.appendChild(top);
    body.forEach(function (r) {
      var line = el("tr");
      r.forEach(function (c, i) { line.appendChild(el(i ? "td" : "th", i ? { "class": "num" } : { scope: "row" }, c)); });
      rows.appendChild(line);
    });
    table.appendChild(thead); table.appendChild(rows); wrap.appendChild(table); box.appendChild(wrap);
  }

  function range(e, format) { return format(e.v) + " [" + format(e.lo) + " to " + format(e.hi) + "]"; }

  function text(root, x, y, cls, value, anchor) {
    root.appendChild(svg("text", { x: x, y: y, "class": cls, "text-anchor": anchor || "start" }, value));
  }
  function line(root, x1, y1, x2, y2, cls) { root.appendChild(svg("line", { x1: x1, y1: y1, x2: x2, y2: y2, "class": cls })); }
  function bar(root, x, y, w, h, cls) { root.appendChild(svg("rect", { x: x, y: y, width: Math.max(w, 1), height: h, rx: Math.min(3, w / 2, h / 2), "class": "bar " + cls })); }

  /* Horizontal bars with intervals. On a phone the label sits above its bar. */
  function rowBars(root, width, o) {
    var narrow = width < 620, left = narrow ? 2 : 220, right = width - (narrow ? 48 : 60);
    var step = narrow ? 58 : 44, top = o.goal ? 30 : 8, x = scale(0, o.max, left, right);
    var bottom = top + o.rows.length * step;
    o.ticks.forEach(function (t) {
      line(root, x(t), top, x(t), bottom, "gridline");
      text(root, x(t), bottom + 17, "tick", o.format(t), t === 0 && narrow ? "start" : "middle");
    });
    o.rows.forEach(function (r, i) {
      var y = top + i * step, at = narrow ? y + 26 : y + 11;
      if (narrow) { text(root, left, y + 18, "row-label", r.name); }
      else { text(root, left - 12, r.note ? y + 18 : y + 26, "row-label", r.name, "end"); }
      if (r.note) { text(root, narrow ? width - 2 : left - 12, narrow ? y + 18 : y + 34, "row-note", r.note, "end"); }
      bar(root, left, at, x(r.v) - left, 20, r.cls);
      line(root, x(r.lo), at + 10, x(r.hi), at + 10, "whisker");
      text(root, Math.max(x(r.hi), x(r.v)) + 7, at + 14, "bar-value", o.format(r.v, true));
      hit(root, left, y + 2, right - left, step - 4, o.readout, r.say);
    });
    if (o.goal) {
      /* On a phone the line is broken where a row's words are, so it never runs through them. */
      if (narrow) { o.rows.forEach(function (r, i) { line(root, x(o.goal), top + i * step + 24, x(o.goal), top + i * step + 48, "goal"); }); }
      else { line(root, x(o.goal), top - 8, x(o.goal), bottom, "goal"); }
      text(root, x(o.goal), 14, "tick", o.goalLabel, "end");
    }
    return bottom + 28;
  }

  /* The picker --------------------------------------------------------------------- */

  function picker(data) {
    var level = byId("level"), wait = byId("wait");
    wait.max = data.waits.length - 1;
    wait.value = data.waits.indexOf(data.target);
    var now = function () { return { at: data.picker[Number(level.value)], i: Number(wait.value) }; };
    var paint = chart("try-chart", "Share of requests answered within the chosen wait, by setup", function (root, width) {
      var s = now(), seconds = data.waits[s.i];
      return rowBars(root, width, {
        max: 1, ticks: [0, 0.25, 0.5, 0.75, 1], goal: 0.95, goalLabel: "95 in 100", readout: "try-readout",
        format: function (v) { return percent(v); },
        rows: s.at.setups.map(function (r) {
          var w = r.within[s.i];
          return {
            name: r.name, note: dollars(r.cost.v) + " per 1,000 right", v: w[0], lo: w[1], hi: w[2],
            cls: w[0] >= 0.95 ? "k0" : "mute",
            say: r.name + ": " + percent(w[0]) + " answered within " + seconds + " s (95% interval " + percent(w[1]) + " to " + percent(w[2]) + "), at " + range(r.cost, dollars) + " per 1,000 right answers"
          };
        })
      });
    });
    var update = function () {
      var s = now(), seconds = data.waits[s.i], best = s.at.cheapest[s.i];
      byId("wait-value").textContent = seconds + " seconds";
      wait.setAttribute("aria-valuetext", seconds + " seconds");
      var found = s.at.setups.filter(function (r) { return r.key === best; })[0];
      byId("try-answer").textContent = found
        ? found.name + ", at " + dollars(found.cost.v) + " per 1,000 right answers, is the cheapest that answers 95 in 100 within " + seconds + " seconds."
        : "None of these answers 95 in 100 within " + seconds + " seconds.";
      byId("try-readout").textContent = "";
      paint();
      numbers("try-numbers", ["Setup", "Within " + seconds + " s", "US$ per 1,000 right"], s.at.setups.map(function (r) {
        var w = r.within[s.i];
        return [r.name, range({ v: w[0], lo: w[1], hi: w[2] }, percent), range(r.cost, dollars)];
      }));
    };
    level.addEventListener("change", update);
    wait.addEventListener("input", update);
    legend("try-legend", [["sw-k0", "answers 95 in 100 in time"], ["sw-mute", "does not"]]);
    update();
  }

  /* Arrivals: three hours on one scale. */
  function arrivals(rows) {
    var names = { busiest: "The busiest hour of the week", ramp: "An hour when traffic climbs", quiet: "A quiet hour" };
    var most = Math.max.apply(null, rows.map(function (r) { return Math.max.apply(null, r.minutes); }));
    chart("arrivals-chart", "Requests sent in each minute of the three replayed hours, on one scale", function (root, width) {
      var panel = 118, left = 34, right = width - 4;
      rows.forEach(function (r, p) {
        var top = p * panel + 24, base = p * panel + panel - 14, y = scale(0, most, base, top), w = (right - left) / 60;
        text(root, left, top - 9, "row-label", names[r.window]);
        [0, 100].forEach(function (t) { line(root, left, y(t), right, y(t), "gridline"); text(root, left - 6, y(t) + 4, "tick", t, "end"); });
        r.minutes.forEach(function (n, m) {
          bar(root, left + m * w + 0.75, y(n), w - 1.5, base - y(n), "k0");
          hit(root, left + m * w, top, w, base - top, "arrivals-readout", names[r.window] + ", minute " + (m + 1) + ": " + n + " requests");
        });
      });
      text(root, left, rows.length * panel + 6, "tick", "minute 1");
      text(root, right, rows.length * panel + 6, "tick", "minute 60", "end");
      return rows.length * panel + 14;
    });
    numbers("arrivals-numbers", ["Hour", "Requests", "Quietest minute", "Busiest minute"], rows.map(function (r) {
      return [names[r.window], count(r.minutes.reduce(function (a, b) { return a + b; }, 0)), Math.min.apply(null, r.minutes), Math.max.apply(null, r.minutes)];
    }));
  }

  /* Lines over a log axis: one or two series of estimates. */
  function lines(id, title, o) {
    chart(id, title, function (root, width) {
      var left = 58, right = width - 16, top = 26, base = 270;
      var x = logScale(o.x[0], o.x[1], left + 14, right - 14), y = o.logY ? logScale(o.y[0], o.y[1], base, top) : scale(o.y[0], o.y[1], base, top);
      text(root, 0, 13, "axis-title", o.yTitle);
      o.yTicks.forEach(function (t) { line(root, left, y(t), right, y(t), "gridline"); text(root, left - 8, y(t) + 4, "tick", o.yFormat(t), "end"); });
      o.xTicks.forEach(function (t) { text(root, x(t), base + 19, "tick", count(t) === "0" || t < 10 ? t : count(t), "middle"); });
      text(root, (left + right) / 2, base + 40, "axis-title", o.xTitle, "middle");
      o.series.forEach(function (s) {
        root.appendChild(svg("polyline", { points: s.at.map(function (p) { return x(p.x) + "," + y(p.e.v); }).join(" "), "class": "series " + s.cls, fill: "none" }));
        s.at.forEach(function (p) {
          line(root, x(p.x), y(p.e.lo), x(p.x), y(p.e.hi), "whisker");
          root.appendChild(svg("circle", { cx: x(p.x), cy: y(p.e.v), r: 5, "class": "dot " + s.cls }));
        });
      });
      o.series.forEach(function (s) {
        s.at.forEach(function (p) { hit(root, x(p.x) - 13, y(p.e.v) - 13, 26, 26, o.readout, p.say); });
      });
      return base + 50;
    });
  }

  function breakeven(rows) {
    var series = function (key, name, cls) {
      return { cls: cls, at: rows.map(function (r) {
        return { x: Number(r.rate), e: r[key], say: name + " at " + r.rate + " requests a second: " + range(r[key], dollars) + " per 1,000 right answers" };
      }) };
    };
    lines("even-chart", "Cost per 1,000 right answers at three levels of traffic, one machine against the cluster", {
      x: [0.25, 2.49], y: [0, 2], xTicks: rows.map(function (r) { return Number(r.rate); }), yTicks: [0, 0.5, 1, 1.5, 2],
      yFormat: function (v) { return v.toFixed(2); }, yTitle: "US$ per 1,000 right answers", xTitle: "requests a second",
      readout: "even-readout", series: [series("C", "Cluster that scales itself", "k0"), series("A", "One machine left on", "k1")]
    });
    legend("even-legend", [["sw-k0", "cluster that scales itself"], ["sw-k1", "one machine left on"]]);
    numbers("even-numbers", ["Requests a second", "One machine, US$", "Cluster, US$"], rows.map(function (r) {
      return [r.rate, range(r.A, function (v) { return v.toFixed(2); }), range(r.C, function (v) { return v.toFixed(2); })];
    }));
  }

  function scorers(rows) {
    [["card", "Card risk scorer"], ["transfer", "Transfer scorer"]].forEach(function (kind) {
      var series = function (on, name, cls) {
        return { cls: cls, at: rows.filter(function (r) { return r.scorer === kind[0] && r.on === on; }).map(function (r) {
          return { x: r.rows, e: r.usd, say: kind[1] + ", " + name + ", " + count(r.rows) + " at a time: US$" + plain(r.usd.v) + " per million scores (95% interval " + plain(r.usd.lo) + " to " + plain(r.usd.hi) + ")" };
        }) };
      };
      lines(kind[0] + "-chart", kind[1] + ": cost per million scores by how many are scored in one call, CPU against GPU", {
        x: [1, 131072], y: [0.00005, 0.2], logY: true, xTicks: [1, 64, 1024, 16384], yTicks: [0.0001, 0.001, 0.01, 0.1],
        yFormat: String, yTitle: kind[1] + ", US$ per million scores", xTitle: "scored in one call",
        readout: "scorers-readout", series: [series("gpu", "GPU", "k0"), series("cpu", "ordinary processor", "k1")]
      });
    });
    legend("scorers-legend", [["sw-k0", "on the GPU machine"], ["sw-k1", "on an ordinary processor"]]);
    numbers("scorers-numbers", ["Scorer and machine", "Rows a call", "US$ per million scores"], rows.map(function (r) {
      return [(r.scorer === "card" ? "Card risk" : "Transfer") + ", " + (r.on === "gpu" ? "GPU" : "CPU"), count(r.rows), plain(r.usd.v) + " [" + plain(r.usd.lo) + " to " + plain(r.usd.hi) + "]"];
    }));
  }

  /* Stacked horizontal bars, a gap between parts. */
  function stacks(id, title, o) {
    chart(id, title, function (root, width) {
      var narrow = width < 620, left = narrow ? 2 : 220, right = width - (narrow ? 62 : 80), step = narrow ? 58 : 44;
      var x = scale(0, o.max, left, right), bottom = 8 + o.rows.length * step;
      o.ticks.forEach(function (t) {
        line(root, x(t), 8, x(t), bottom, "gridline");
        text(root, x(t), bottom + 17, "tick", o.format(t), t === 0 && narrow ? "start" : "middle");
      });
      o.rows.forEach(function (r, i) {
        var y = 8 + i * step, at = narrow ? y + 26 : y + 11, sum = 0;
        text(root, narrow ? left : left - 12, narrow ? y + 18 : y + 26, "row-label", r.name, narrow ? "start" : "end");
        r.parts.forEach(function (p, k) {
          var from = x(sum), to = x(sum + p);
          sum += p;
          if (to - from < 0.5) { return; }
          bar(root, from + 1, at, Math.max(to - from - 2, 1), 20, o.classes[k]);
        });
        text(root, x(sum) + 7, at + 14, "bar-value", r.total);
        hit(root, left, y + 2, right - left, step - 4, o.readout, r.say);
      });
      return bottom + 28;
    });
    legend(o.legend, o.names.map(function (n, k) { return ["sw-" + o.classes[k], n]; }));
    numbers(o.numbers, o.head, o.rows.map(function (r) { return [r.name].concat(r.cells); }));
  }

  function bill(rows) {
    var names = ["GPU machines", "running the cluster", "disks and addresses"];
    stacks("bill-chart", "The bill for the busiest hour, by part, for four setups", {
      max: 2.8, ticks: [0, 0.5, 1, 1.5, 2, 2.5], format: function (v) { return v.toFixed(2); },
      classes: ["k0", "k1", "mute"], names: names, legend: "bill-legend", numbers: "bill-numbers", readout: "bill-readout",
      head: ["Setup, US$"].concat(names),
      rows: rows.map(function (r) {
        var parts = [r.parts.gpu, r.parts.system + r.parts.eks, r.parts.rest];
        var total = parts.reduce(function (a, b) { return a + b; }, 0);
        return {
          name: r.name, parts: parts, total: dollars(total), cells: parts.map(function (v) { return v.toFixed(2); }),
          say: r.name + ": " + dollars(total) + ". " + names.map(function (n, k) { return n + " " + dollars(parts[k]); }).join(", ")
        };
      })
    });
  }

  function coldstart(rows) {
    var names = ["machine starts", "software downloads", "model arrives", "model loads"];
    stacks("cold-chart", "Seconds from asking for a new machine to its first word, by stage, for four ways of storing the model", {
      max: 780, ticks: [0, 180, 360, 540, 720], format: function (v) { return v / 60 + (v === 720 ? " min" : ""); },
      classes: ["mute", "k0", "k1", "k2"], names: names, legend: "cold-legend", numbers: "cold-numbers", readout: "cold-readout",
      head: ["Model kept in"].concat(names.map(function (n) { return n + ", s"; }), ["whole start, s"]),
      rows: rows.map(function (r) {
        var parts = r.parts.slice(0, 4);
        return {
          name: r.name, parts: parts, total: Math.round(r.total.v) + " s",
          cells: parts.map(Math.round).concat([range(r.total, Math.round)]),
          say: r.name + ": " + range(r.total, Math.round) + " s in all. " + names.map(function (n, k) { return n + " " + Math.round(parts[k]) + " s"; }).join(", ")
        };
      })
    });
  }

  function reclaim(rows) {
    var names = { "Neither": "No protection", "Handler only": "Early warning only", "Spare only": "Spare machine only", "Handler and spare": "Warning and spare" };
    chart("reclaim-chart", "Share of requests lost in the 15 minutes after a machine was taken away", function (root, width) {
      return rowBars(root, width, {
        max: 100, ticks: [0, 25, 50, 75, 100], readout: "reclaim-readout",
        format: function (v, exact) { return points(v, exact && v < 10 ? 1 : 0); },
        rows: rows.map(function (r) {
          var f = r.failed;
          return { name: names[r.name], v: f.v, lo: f.lo, hi: f.hi, cls: "k0", say: names[r.name] + ": " + range(f, function (v) { return points(v, v < 10 ? 1 : 0); }) + " of requests lost" };
        })
      });
    });
    numbers("reclaim-numbers", ["Setup", "Requests lost"], rows.map(function (r) {
      return [names[r.name], range(r.failed, function (v) { return points(v, v < 10 ? 1 : 0); })];
    }));
  }

  /* Dots with intervals on a cut axis: a share near 100 cannot be a bar from zero. */
  function answers(rows) {
    var names = { "default": "Normal mode", invariant: "Repeatable mode" };
    chart("same-chart", "Share of answers identical to the unhurried run, by how many requests are in progress at once", function (root, width) {
      var narrow = width < 620, left = narrow ? 128 : 220, right = width - 60, step = 32, x = scale(97, 100, left, right), bottom = 8 + rows.length * step;
      [97, 98, 99, 100].forEach(function (t) { line(root, x(t), 8, x(t), bottom, "gridline"); text(root, x(t), bottom + 17, "tick", t + "%", "middle"); });
      rows.forEach(function (r, i) {
        var y = 8 + i * step + step / 2, cls = r.mode === "default" ? "k0" : "k1";
        text(root, left - 12, y + 4, "row-label", (narrow ? names[r.mode].split(" ")[0] + ", " + r.at : names[r.mode] + ", " + r.at + " at once"), "end");
        line(root, x(r.same.lo), y, x(r.same.hi), y, "whisker");
        root.appendChild(svg("circle", { cx: x(r.same.v), cy: y, r: 5, "class": "dot " + cls }));
        text(root, right + 10, y + 4, "bar-value", points(r.same.v, 1));
        hit(root, left, y - step / 2 + 2, right - left, step - 4, "same-readout", names[r.mode] + ", " + r.at + " at once: " + range(r.same, function (v) { return points(v, 1); }) + " identical, " + r.rate + " requests a second");
      });
      return bottom + 28;
    });
    legend("same-legend", [["sw-k0", "normal mode"], ["sw-k1", "repeatable mode"]]);
    numbers("same-numbers", ["Mode", "At once", "Identical answers", "Requests a second"], rows.map(function (r) {
      return [names[r.mode], r.at, range(r.same, function (v) { return points(v, 1); }), r.rate];
    }));
  }

  function engines(rows) {
    var levels = [1, 2, 4, 8, 64], names = ["vLLM", "Triton", "TensorRT-LLM"];
    var at = function (name, n) { return rows.filter(function (r) { return r.engine === name && r.at === n; })[0]; };
    chart("engines-chart", "Share of requests answered inside the target by three engines, by how many are in progress at once", function (root, width) {
      var left = 44, right = width - 4, top = 26, base = 250, y = scale(0, 100, base, top), group = (right - left) / levels.length;
      var w = Math.min(34, (group - 16) / 3);
      text(root, 0, 13, "axis-title", "answered within the target");
      [0, 25, 50, 75, 100].forEach(function (t) { line(root, left, y(t), right, y(t), "gridline"); text(root, left - 8, y(t) + 4, "tick", t + "%", "end"); });
      levels.forEach(function (n, g) {
        var middle = left + g * group + group / 2;
        text(root, middle, base + 19, "tick", n, "middle");
        names.forEach(function (name, k) {
          var r = at(name, n), from = middle + (k - 1.5) * w;
          bar(root, from + 1, y(r.inside.v), w - 2, base - y(r.inside.v), "k" + k);
          line(root, from + w / 2, y(r.inside.lo), from + w / 2, y(r.inside.hi), "whisker");
          hit(root, from, top, w, base - top, "engines-readout", name + ", " + n + " at once: " + range(r.inside, points) + " inside the target, " + range(r.rate, function (v) { return v.toFixed(2); }) + " requests a second");
        });
      });
      text(root, (left + right) / 2, base + 40, "axis-title", "requests in progress at once", "middle");
      return base + 50;
    });
    legend("engines-legend", names.map(function (n, k) { return ["sw-k" + k, n]; }));
    numbers("engines-numbers", ["Engine", "At once", "Inside target", "Requests a second"], rows.map(function (r) {
      return [r.engine, r.at, range(r.inside, points), range(r.rate, function (v) { return v.toFixed(2); })];
    }));
  }

  /* Loading ------------------------------------------------------------------------ */

  function start(data) {
    picker(data);
    arrivals(data.arrivals);
    breakeven(data.breakeven);
    bill(data.bill);
    coldstart(data.coldstart);
    reclaim(data.reclaim);
    answers(data.answers);
    engines(data.engines);
    scorers(data.scorers);
    repaint();
    window.addEventListener("resize", repaint);
  }

  fetch("data.json", { cache: "no-cache" })
    .then(function (response) {
      if (!response.ok) { throw new Error("data.json: HTTP " + response.status); }
      return response.json();
    })
    .then(start)
    .catch(function (error) {
      var box = byId("failure");
      box.textContent = "The charts could not load (" + error.message + "). Every number is also in the repository's README.";
      box.hidden = false;
    });
})();
