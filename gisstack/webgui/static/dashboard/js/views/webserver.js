// Web server: which proxy stands in front of the stack (Caddy, Nginx or an external one), its state and controls, domain / HTTPS settings,
// and switching. A change is explained first and needs a confirmation; the server side checks the new configuration and rolls back on failure.
import { get, post, runJob } from "../api.js";
import { h, append, clear, done, errorBox, badge, toast, confirmBox, modal, kv } from "../ui.js";
import * as state from "../state.js";
import { control } from "./infra.js";
import { t } from "../i18n.js";

// pure: the selected mode of a configuration (older ones have only the component ticks)
export function selectedMode(cfg) {
  const c = cfg || {}, comps = c.components || {};
  if (c.web_server) return c.web_server;
  if (comps.nginx) return "nginx";
  return comps.caddy === false ? "external" : "caddy";
}

export default {
  title: () => "web სერვერი",
  async mount(root) {
    const { catalog } = await get("/api/v1/catalog");
    const cfg = state.getConfig();
    const current = selectedMode(cfg);
    const status = h("div", { class: "card" });
    const form = h("div", { class: "card stack" });
    const log = h("pre", { class: "log", hidden: true, "aria-label": "ოპერაციის ლოგი" });
    append(root, [h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "web სერვერი"), h("p", { class: "muted" }, state.describe()))), status, form, log]);

    const radios = (catalog.web_servers || []).map((m) => h("label", { class: "check", for: "ws-" + m.id },
      h("input", { type: "radio", name: "ws-mode", id: "ws-" + m.id, value: m.id, checked: m.id === current }), m.ka));
    const field = (id, label, value, type = "text") => h("div", { class: "field" }, h("label", { for: id }, label), h("input", { id, type, value: value === undefined || value === null ? "" : value, autocomplete: "off" }));
    const nginx = cfg.nginx || {};
    const tls = h("select", { id: "ws-tls" }, ...catalog.tls_modes.map((m) => h("option", { value: m.id, selected: m.id === cfg.tls }, m.ka)));
    const nginxBox = h("fieldset", {}, h("legend", {}, "Nginx"),
      field("ws-cert", "საკუთარი სერტიფიკატი (ფაილის გზა სერვერზე)", nginx.cert_file), field("ws-key", "საკუთარი გასაღები (ფაილის გზა სერვერზე)", nginx.key_file),
      field("ws-secret", "TLS Secret-ის სახელი (Kubernetes)", nginx.tls_secret),
      field("ws-timeout", "proxy-ის ლოდინის დრო (წამი)", nginx.proxy_timeout_s || 300, "number"), field("ws-body", "მოთხოვნის მაქსიმალური ზომა (MB)", nginx.max_body_mb || 1024, "number"));
    const apply = h("button", { type: "button", class: "btn primary", onclick: change }, "გამოყენება");
    append(form, [h("h2", {}, "არჩევანი და პარამეტრები"), h("fieldset", {}, h("legend", {}, "რომელი web სერვერი"), ...radios),
      field("ws-domain", "დომენი", cfg.domain), field("ws-email", "ელ-ფოსტა (Let's Encrypt)", cfg.email, "email"),
      h("div", { class: "field" }, h("label", { for: "ws-tls" }, "HTTPS"), tls), nginxBox, h("div", { class: "actions" }, apply)]);

    const chosen = () => (form.querySelector("input[name=ws-mode]:checked") || {}).value || current;
    const showNginx = () => { nginxBox.hidden = chosen() !== "nginx"; };
    form.addEventListener("change", showNginx); showNginx();

    function edited() {
      const v = (id) => form.querySelector("#" + id).value.trim();
      return Object.assign({}, state.getConfig(), { domain: v("ws-domain"), email: v("ws-email"), tls: tls.value,
        nginx: { cert_file: v("ws-cert"), key_file: v("ws-key"), tls_secret: v("ws-secret"), proxy_timeout_s: Number(v("ws-timeout")), max_body_mb: Number(v("ws-body")) } });
    }
    const lines = (l) => { log.textContent += l.join("\n") + "\n"; log.scrollTop = log.scrollHeight; };
    function busy(on) { root.querySelectorAll("button").forEach((b) => { b.disabled = on; }); if (on) { log.hidden = false; log.textContent = ""; } }

    async function change() {
      const next = edited(), mode = chosen();
      let plan;
      try { plan = await post("/api/v1/webserver/plan", Object.assign(state.ctx(), { config: next, web_server: mode })); }
      catch (e) { toast(e.message, "bad"); return; }
      const text = h("div", {}, h("p", { class: "mono" }, `${plan.current} -> ${plan.selected} (${plan.target})`),
        h("ul", {}, ...[...plan.implications, ...(plan.warnings || [])].map((x) => h("li", {}, x))));
      if ((await modal({ title: "web სერვერის შეცვლა", body: text, actions: [{ label: "გაუქმება", value: false }, { label: "გამოყენება", value: true, kind: "danger" }] })) !== true) return;
      busy(true);
      try {
        const res = await runJob("/api/v1/webserver/switch", Object.assign(state.ctx(), { config: next, web_server: mode, confirm: true, save: true }), { onLines: lines });
        if (res.ok) state.replaceConfig(Object.assign({}, next, { web_server: mode, components: Object.assign({}, next.components, { caddy: mode === "caddy", nginx: mode === "nginx" }) }));
        toast(res.ok ? t("დასრულდა") : t("ვერ დასრულდა"), res.ok ? "ok" : "bad");
      } catch (e) { toast(e.message, "bad"); }
      busy(false);
      await load();
    }

    async function act(action) {
      if (action !== "start" && !(await confirmBox("web სერვერის გაჩერება ან გადატვირთვა GIS სერვისებზე წვდომას შეწყვეტს. გავაგრძელო?", { danger: true }))) return;
      busy(true);
      try { const ok = await control(action, [selectedMode(state.getConfig())], log); toast(ok ? t("დასრულდა") : t("ვერ დასრულდა"), ok ? "ok" : "bad"); }
      catch (e) { toast(e.message, "bad"); }
      busy(false);
      await load();
    }

    async function check() {
      busy(true);
      try { const res = await runJob("/api/v1/webserver/validate", state.ctx(), { onLines: lines }); toast(res.ok ? t("დასრულდა") : t("ვერ დასრულდა"), res.ok ? "ok" : "bad"); }
      catch (e) { toast(e.message, "bad"); }
      busy(false);
    }

    async function load() {
      const mode = selectedMode(state.getConfig());
      if (mode === "external") {
        clear(status); done(status);
        append(status, [h("h2", {}, "მდგომარეობა"), h("p", {}, "გარე რეჟიმი: gisstack web სერვერს არ მართავს.")]);
        return;
      }
      let res;
      try { res = await post("/api/v1/ops/status", state.ctx({ components: [mode] })); }
      catch (e) { clear(status); errorBox(status, e, load); return; }
      const row = res.rows.find((r) => r.id === mode);
      clear(status); done(status);
      append(status, [h("h2", {}, "მდგომარეობა"), row ? kv([["web სერვერი", h("span", {}, mode === "nginx" ? "Nginx" : "Caddy", " ", badge(row.state))], ["unit", h("span", { class: "mono" }, row.unit)],
        ["მისამართები", row.listen.length ? h("span", { class: "mono" }, row.listen.join(", ")) : ""]]) : h("p", {}, "ეს პროგრამა არჩეულ კონფიგურაციაში არ არის"),
      h("div", { class: "actions" }, ...[["start", "გაშვება"], ["stop", "გაჩერება"], ["restart", "გადატვირთვა"]].map(([a, l]) => h("button", { type: "button", class: "btn", onclick: () => act(a) }, l)),
        h("button", { type: "button", class: "btn", onclick: check }, "კონფიგურაციის შემოწმება"), h("a", { class: "btn", href: "#/logs?c=" + mode }, "ლოგები"))]);
    }
    await load();
    return { refresh: load };
  },
};
