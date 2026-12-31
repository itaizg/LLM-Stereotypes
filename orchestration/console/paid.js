// --- what a paid run costs, and who agrees to it ---

// Rounded up, so that no amount on the page is below the one that is approved.
function money(value) {
  const digits = value && value < 1 ? 4 : 2, scale = 10 ** digits;
  const cents = Math.ceil(Number((value * scale).toFixed(4))) / scale;
  return "$" + cents.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function planLines(plan) {
  const cost = el("p", plan.expected_usd === null ? "Cost not known" : `${money(plan.expected_usd)} expected`, "price");
  const list = el("ul");
  for (const model of plan.models) {
    const price = model.in_usd_per_mtok === null ? "no price"
      : `$${model.in_usd_per_mtok} in and $${model.out_usd_per_mtok} out per million tokens`;
    list.append(el("li", `${words(model.role)}: ${model.model}, ${price}`));
  }
  const limits = Object.entries(plan.limits).map(([name, value]) => `${words(name)} ${value.toLocaleString()}`);
  if (limits.length) list.append(el("li", "Limits: " + limits.join(", ")));
  list.append(...plan.notes.map((note) => el("li", note)));
  const lines = [cost, list];
  if (plan.unknown_cost_reason) lines.push(el("p", plan.unknown_cost_reason, "error"));
  return lines;
}

// One form's plan. ``send`` gets it together with the answer; the server decides again.
class Approval {
  constructor({ box, allowance, button, error, verb, ask, send }) {
    Object.assign(this, { box, allowance, button, error, verb, ask, send });
    this.plan = null;
    this.asked = 0;  // a plan asked for before the last change is not shown
  }

  forget() { this.asked += 1; this.plan = null; this.box.replaceChildren(); }
  set(plan) { this.plan = plan; this.box.replaceChildren(...planLines(plan)); }

  get byHand() { return this.plan.expected_usd >= Number(this.allowance.value); }

  show(busy) {
    const amount = this.allowance.value !== "" && this.allowance.validity.valid;
    const unknown = this.plan && this.plan.expected_usd === null;
    this.button.disabled = Boolean(busy || !amount || unknown);
    setText(this.button, !this.plan ? "Check the cost" : unknown ? "Cannot start"
      : this.byHand ? `Approve ${money(this.plan.expected_usd)} and ${this.verb}`
      : this.verb.replace(/^./, (first) => first.toUpperCase()));
  }

  // Check the cost the first time; start it the second.
  async submit() {
    this.error.textContent = "";
    const asked = this.asked;
    try {
      if (!this.plan) {
        this.box.replaceChildren(el("p", "Working out the cost\u2026", "muted"));
        const { plan } = await this.ask();
        if (asked === this.asked) this.set(plan);
        return;
      }
      await this.send({
        allowance_usd: Number(this.allowance.value), fingerprint: this.plan.fingerprint,
        expected_usd: this.plan.expected_usd, approve: this.byHand,
      });
      this.forget();
      this.allowance.value = this.allowance.defaultValue;
    } catch (error) {
      if (!this.plan) this.box.replaceChildren();
      if (error.plan) this.set(error.plan);
      this.error.textContent = error.message.replace(/^./, (first) => first.toUpperCase());
    }
  }
}
