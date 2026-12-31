// --- what only one kind of paid run has: its form, its options and its words ---

const JUDGES = {
  box: "judge",
  head: "Judges",
  options() {
    const trial = document.querySelector("[name=size]:checked").value === "trial";
    return { model_a: $("model-a").value, model_b: $("model-b").value, trial };
  },
  ready: () => Boolean($("model-a").value && $("model-b").value),
  row: (run) => run.options.trial ? "test run" : "full benchmark",
  about: (run) => `${run.options.model_a} and ${run.options.model_b}`,
  resuming: "Answers already paid for are kept. This covers only what is left.",
  ended: "",
  offered: null,
  // Asked for on first use: it reads the price list, which takes a moment.
  offer() { this.offered ??= this.load(); },
  async load() {
    try {
      const form = await get("/api/judge");
      for (const [id, models, last] of [["model-a", form.a, form.last.model_a], ["model-b", form.b, form.last.model_b]]) {
        fill(id, models, last);
      }
    } catch (error) {
      this.offered = null;  // choosing Judges again asks again
      $("start-error").textContent = "The judge models cannot be read: " + error.message;
      return;
    }
    showForm();
  },
};

const AGENT = {
  box: "agent",
  head: "Agent",
  options: () => ({ config: $("config").value }),
  ready: () => Boolean($("config").value),
  row: (run) => run.options.config,
  about: (run) => run.options.config,
  traced: true,
  resuming: "The agent has not started, so nothing was spent. This covers the whole run.",
  ended: "An agent run cannot continue where it ended. Start a new one instead.",
  offer() {},
};

const PAID = { judges: JUDGES, agent: AGENT };

function fill(id, names, last) {
  $(id).replaceChildren(...names.map((name) => new Option(name, name, false, name === last)));
}

// The link comes from the run's own output, so the page checks it once more.
function webAddress(text) {
  const address = URL.parse(text || "");
  return address && ["http:", "https:"].includes(address.protocol) ? address.href : null;
}

const isOver = (run) => !["queued", "running"].includes(run.state);

function showTrace(run) {
  const paid = PAID[run.kind], unsaid = paid && paid.traced && isOver(run) && !run.trace;
  const trace = unsaid ? { note: "the agent ended before it said where its trace is" } : run.trace || {};
  const address = webAddress(trace.url);
  $("trace").hidden = !address;
  if (address) $("trace").href = address;
  $("trace-note").hidden = !trace.note;
  setText($("trace-note"), trace.note ? `No trace link: ${trace.note}` : "");
}

// Why there is no Resume button, and how to keep the files that were not copied.
function showEnded(run) {
  const over = ["failed", "cancelled", "interrupted"].includes(run.state);
  const note = over && !run.resume && PAID[run.kind] ? PAID[run.kind].ended : "";
  $("ended").hidden = !note && !run.upload;
  setText($("ended").querySelector("p"), note);
  $("upload").hidden = !run.upload;
  setText($("upload").querySelector("code"), run.upload || "");
}
