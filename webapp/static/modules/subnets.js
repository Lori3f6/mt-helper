import { $ } from "./dom.js";

const TAILSCALE_SUBNETS = [
  "100.64.0.0/10", "fd7a:115c:a1e0::/48", "127.0.0.0/8", "::1/128",
];

function subnetField() {
  return $("#connection-settings-form").elements.namedItem("web_allowed_subnets");
}

function subnetInputs() {
  return [...document.querySelectorAll("#allowed-subnet-list input")];
}

function syncSubnets() {
  const field = subnetField();
  field.value = $("#limit-web-subnets").checked
    ? subnetInputs().map((input) => input.value.trim()).filter(Boolean).join(", ") : "";
  $("#allowed-subnets").dataset.value = field.value;
  field.dispatchEvent(new Event("input", { bubbles: true }));
}

function addSubnetRow(value = "") {
  const row = document.createElement("div");
  row.className = "allowed-subnet-row";
  const input = document.createElement("input");
  input.type = "text";
  input.value = value;
  input.placeholder = "例如 192.168.0.0/16";
  input.setAttribute("aria-label", "允许访问的 IP 网段（CIDR）");
  input.addEventListener("input", syncSubnets);
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "button secondary small";
  remove.textContent = "移除";
  remove.setAttribute("aria-label", `移除网段 ${value || "空白项"}`);
  remove.addEventListener("click", () => { row.remove(); syncSubnets(); });
  row.append(input, remove);
  $("#allowed-subnet-list").append(row);
  return input;
}

export function renderAllowedSubnets() {
  const field = subnetField();
  const root = $("#allowed-subnets");
  if (root.dataset.value === field.value) return;
  const values = field.value.split(/[\n,]/).map((value) => value.trim()).filter(Boolean);
  $("#limit-web-subnets").checked = values.length > 0;
  $("#allowed-subnet-editor").hidden = !values.length;
  $("#allowed-subnet-list").replaceChildren();
  values.forEach(addSubnetRow);
  root.dataset.value = field.value;
}

export function bindAllowedSubnets() {
  $("#limit-web-subnets").addEventListener("change", (event) => {
    $("#allowed-subnet-editor").hidden = !event.target.checked;
    if (event.target.checked && !subnetInputs().length) addSubnetRow();
    syncSubnets();
  });
  $("#add-allowed-subnet").addEventListener("click", () => {
    addSubnetRow().focus();
    syncSubnets();
  });
  $("#add-tailscale-subnets").addEventListener("click", () => {
    for (const input of subnetInputs()) {
      if (!input.value.trim()) input.closest(".allowed-subnet-row").remove();
    }
    const existing = new Set(subnetInputs().map((input) => input.value.trim()));
    for (const subnet of TAILSCALE_SUBNETS) {
      if (!existing.has(subnet)) addSubnetRow(subnet);
    }
    syncSubnets();
  });
}

function validSubnet(value) {
  const parts = value.split("/");
  if (parts.length !== 2 || !/^\d+$/.test(parts[1])) return false;
  const address = parts[0];
  const prefix = Number(parts[1]);
  if (address.includes(":")) {
    if (prefix > 128) return false;
    try { return new URL(`http://[${address}]/`).hostname.startsWith("["); }
    catch { return false; }
  }
  if (prefix > 32) return false;
  const octets = address.split(".");
  return octets.length === 4 && octets.every((octet) => /^\d{1,3}$/.test(octet)
    && Number(octet) <= 255 && (octet.length === 1 || !octet.startsWith("0")));
}

export function validateAllowedSubnets() {
  if (!$("#limit-web-subnets").checked) return "";
  const inputs = subnetInputs();
  if (!inputs.length || inputs.some((input) => !input.value.trim())) {
    return "请为每个允许访问的网段填写 CIDR，或移除空白项";
  }
  for (const input of inputs) {
    if (!validSubnet(input.value.trim())) return `允许访问网段格式无效：${input.value.trim()}`;
  }
  return "";
}
