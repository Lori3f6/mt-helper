import { requestJson } from "./api.js";
import { autoSaveFor, bindAutoSave, resumeAutoSaves } from "./autosave.js";
import { $, showToast } from "./dom.js";
import { escapeHtml } from "./format.js";
import { loadMessages } from "./messages.js";
import { hideSecretField } from "./settings.js";
import { state } from "./state.js";
import { connectStatusEvents, disconnectStatusEvents } from "./streams.js";

let startApp = async () => {};
let savedAuthSettings = null;
let authSettingsVersion = 0;
export function configureAuth({ onAuthenticated }) { startApp = onAuthenticated; }

export function setAuthTokens(tokens) {
  state.auth.apiKey = tokens.api_key || "";
  state.auth.csrfToken = tokens.csrf_token || "";
  state.auth.authenticated = true;
  state.auth.enabled = true;
  $("#auth-login-overlay").hidden = true;
  $("#logout-button").hidden = false;
  disconnectStatusEvents();
  connectStatusEvents();
  if (state.messagePanelOpen) loadMessages(1);
  resumeAutoSaves();
}

export function showAuthLogin(note = "请输入用户名和密码。", isError = false) {
  const overlay = $("#auth-login-overlay");
  overlay.hidden = false;
  $("#auth-login-note").textContent = note;
  $("#auth-login-error").textContent = isError ? note : "";
  $("#logout-button").hidden = true;
  const canPasskey = state.auth.status.has_passkeys
    && state.auth.status.webauthn_available
    && window.isSecureContext
    && Boolean(navigator.credentials?.get);
  $("#auth-passkey-login").hidden = !canPasskey;
}

export async function submitPasswordLogin(event) {
  event?.preventDefault();
  const username = $("#auth-login-username").value.trim();
  const passwordField = $("#auth-login-password");
  const password = passwordField.value;
  $("#auth-login-error").textContent = "正在验证…";
  try {
    const result = await requestJson("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
    state.auth.status.enabled = true;
    setAuthTokens(result);
    $("#auth-login-error").textContent = "";
    await startApp();
  } catch (error) {
    const suffix = error.status === 429 ? `（请等待 ${error.retryAfter || 30} 秒）` : "";
    $("#auth-login-error").textContent = `${error.message}${suffix}`;
  } finally {
    passwordField.value = "";
    hideSecretField(passwordField);
  }
}

export async function submitPasskeyLogin() {
  const username = $("#auth-login-username").value.trim();
  if (!username) {
    $("#auth-login-error").textContent = "请先填写用户名。";
    return;
  }
  if (!window.isSecureContext || !navigator.credentials?.get) {
    $("#auth-login-error").textContent = "通行密钥登录需要 HTTPS 或 localhost 安全上下文。";
    return;
  }
  try {
    $("#auth-login-error").textContent = "正在等待通行密钥…";
    const result = await requestJson("/api/auth/passkeys/login/options", {
      method: "POST",
      body: JSON.stringify({ username }),
    });
    const options = result.options;
    options.challenge = base64UrlToBuffer(options.challenge);
    for (const item of options.allowCredentials || []) {
      item.id = base64UrlToBuffer(item.id);
    }
    const credential = await navigator.credentials.get({ publicKey: options });
    const session = await requestJson("/api/auth/passkeys/login/verify", {
      method: "POST",
      body: JSON.stringify({ credential: serializeAssertion(credential) }),
    });
    setAuthTokens(session);
    await startApp();
  } catch (error) {
    $("#auth-login-error").textContent = error.message || "通行密钥登录失败。";
  }
}

export async function logout() {
  try {
    await requestJson("/api/auth/logout", { method: "POST", body: "{}" });
  } catch (_error) {
    // Clearing the local browser key is sufficient if the session already expired.
  }
  state.auth.apiKey = "";
  state.auth.csrfToken = "";
  state.auth.authenticated = false;
  disconnectStatusEvents();
  showAuthLogin("已退出登录。", false);
}

export function syncAuthSettingsVisibility() {
  const enabled = $("#auth-settings-form").elements.namedItem("enabled").checked;
  document.querySelectorAll("[data-auth-enabled]").forEach((section) => {
    section.hidden = !enabled;
    section.inert = !enabled;
  });
  $("#auth-settings-fields").querySelectorAll("input").forEach((input) => {
    input.disabled = !enabled;
    if (input.type === "number") input.required = enabled;
  });
  const installed = state.auth.status.webauthn_available === true;
  $("#auth-passkey-controls").hidden = !installed;
  $("#auth-passkey-help").hidden = !installed;
  $("#auth-passkey-add").disabled = !savedAuthSettings?.enabled || !state.auth.authenticated
    || !installed || !window.isSecureContext || !navigator.credentials?.create;
  $("#auth-api-key-rotate").disabled = !savedAuthSettings?.enabled;
}

function renderAuthSettings(settings, canApply = (name) => !autoSaveFor($("#auth-settings-form"))?.isDirty(name)) {
  const form = $("#auth-settings-form");
  for (const name of ["enabled", "username", "max_retries", "login_timeout_seconds"]) {
    if (!canApply(name)) continue;
    const field = form.elements.namedItem(name);
    if (field.type === "checkbox") field.checked = settings[name] === true;
    else field.value = settings[name] ?? "";
  }
  $("#auth-api-key-status").textContent = settings.api_key_configured
    ? "已生成服务 API key；明文不会再次显示。"
    : "尚未生成服务 API key。启用网页登录验证时会生成。";
  renderPasskeys(settings.passkeys || []);
  syncAuthSettingsVisibility();
  $("#auth-passkey-status").textContent = !state.auth.status.webauthn_available
    ? "通行密钥依赖尚未安装。"
    : !window.isSecureContext
      ? "当前来源不是安全上下文；请使用 HTTPS 或 localhost。"
      : "当前浏览器支持安全上下文。";
}

export async function loadAuthSettings() {
  const version = ++authSettingsVersion;
  try {
    const settings = await requestJson("/api/auth/settings");
    if (version !== authSettingsVersion) return;
    savedAuthSettings = settings;
    renderAuthSettings(settings);
    autoSaveFor($("#auth-settings-form"))?.initialize();
  } catch (error) {
    if (version === authSettingsVersion) autoSaveFor($("#auth-settings-form"))?.loadFailed(error.message);
  }
}

export function bindAuthAutoSave() {
  const form = $("#auth-settings-form");
  form.elements.namedItem("enabled").addEventListener("change", syncAuthSettingsVisibility);
  syncAuthSettingsVisibility();
  bindAutoSave(form, {
    blurFields: ["username", "password"],
    load: loadAuthSettings,
    ready: () => !savedAuthSettings?.enabled || state.auth.authenticated,
    read: () => form.elements.namedItem("enabled").checked ? ({
      enabled: form.elements.namedItem("enabled").checked,
      username: form.elements.namedItem("username").value.trim(),
      password: form.elements.namedItem("password").value,
      max_retries: Number(form.elements.namedItem("max_retries").value),
      login_timeout_seconds: Number(form.elements.namedItem("login_timeout_seconds").value),
    }) : ({ enabled: false }),
    validate(values) {
      if (values.enabled && !values.username) return "请填写用户名后自动保存";
      if (values.password && values.password.length < 12) return "密码至少需要 12 个字符";
      if (values.enabled && !savedAuthSettings?.configured && !values.password) return "请设置至少 12 个字符的密码后启用登录";
      return "";
    },
    save: (_patch, values) => requestJson("/api/auth/configure", {
      method: "POST", body: JSON.stringify(values), notifyErrors: false,
    }),
    async onSaved(result, { values, isCurrent }) {
      authSettingsVersion += 1;
      const wasAuthenticated = state.auth.authenticated;
      const settings = result.settings;
      savedAuthSettings = settings;
      state.auth.enabled = settings.enabled === true;
      state.auth.status.enabled = state.auth.enabled;
      state.auth.configured = settings.configured === true;
      renderAuthSettings(settings, isCurrent);
      if (result.api_key) {
        $("#auth-api-key-once").value = result.api_key;
        hideSecretField($("#auth-api-key-once"));
        $("#auth-api-key-result").hidden = false;
      } else if (!settings.enabled) {
        $("#auth-api-key-once").value = "";
        $("#auth-api-key-result").hidden = true;
      }
      if (isCurrent("password")) {
        form.elements.namedItem("password").value = "";
        hideSecretField(form.elements.namedItem("password"));
      }
      if (settings.enabled && !wasAuthenticated) {
        $("#auth-login-username").value = values.username;
        if (values.password) {
          $("#auth-login-password").value = values.password;
          await submitPasswordLogin();
        } else showAuthLogin("登录验证已启用，请登录。", false);
      } else if (!settings.enabled) {
        state.auth.apiKey = "";
        state.auth.csrfToken = "";
        state.auth.authenticated = false;
        $("#logout-button").hidden = true;
        $("#auth-api-key-status").textContent = "登录验证已关闭，服务 API key 已撤销。";
        resumeAutoSaves();
      }
      syncAuthSettingsVisibility();
    },
  });
}

export function renderPasskeys(items) {
  const list = $("#auth-passkey-list");
  if (!items.length) {
    list.innerHTML = '<li class="task-meta">尚未注册通行密钥。</li>';
    return;
  }
  list.innerHTML = items.map((item) => `<li>
    <span>${escapeHtml(item.name || "通行密钥")}</span>
    <button class="button danger small auth-passkey-remove" type="button" data-id="${escapeHtml(item.id)}">删除</button>
  </li>`).join("");
}

export function base64UrlToBuffer(value) {
  const normalized = String(value).replaceAll("-", "+").replaceAll("_", "/");
  const binary = atob(normalized + "=".repeat((4 - normalized.length % 4) % 4));
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
}

export function bufferToBase64Url(value) {
  const bytes = new Uint8Array(value);
  let binary = "";
  for (let index = 0; index < bytes.length; index += 1) binary += String.fromCharCode(bytes[index]);
  return btoa(binary).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
}

export function serializeAssertion(credential) {
  return {
    id: credential.id,
    rawId: bufferToBase64Url(credential.rawId),
    type: credential.type,
    authenticatorAttachment: credential.authenticatorAttachment,
    clientExtensionResults: credential.getClientExtensionResults(),
    response: {
      authenticatorData: bufferToBase64Url(credential.response.authenticatorData),
      clientDataJSON: bufferToBase64Url(credential.response.clientDataJSON),
      signature: bufferToBase64Url(credential.response.signature),
      userHandle: credential.response.userHandle
        ? bufferToBase64Url(credential.response.userHandle)
        : null,
    },
  };
}

export function serializeAttestation(credential) {
  return {
    id: credential.id,
    rawId: bufferToBase64Url(credential.rawId),
    type: credential.type,
    authenticatorAttachment: credential.authenticatorAttachment,
    clientExtensionResults: credential.getClientExtensionResults(),
    response: {
      attestationObject: bufferToBase64Url(credential.response.attestationObject),
      clientDataJSON: bufferToBase64Url(credential.response.clientDataJSON),
      transports: credential.response.getTransports?.() || [],
    },
  };
}

export async function registerPasskey() {
  if (!window.isSecureContext || !navigator.credentials?.create) {
    $("#auth-passkey-status").textContent = "通行密钥注册需要 HTTPS 或 localhost 安全上下文。";
    return;
  }
  try {
    $("#auth-passkey-status").textContent = "请在浏览器提示中确认通行密钥…";
    const data = await requestJson("/api/auth/passkeys/register/options", {
      method: "POST",
      body: "{}",
    });
    const options = data.options;
    options.challenge = base64UrlToBuffer(options.challenge);
    options.user.id = base64UrlToBuffer(options.user.id);
    for (const item of options.excludeCredentials || []) item.id = base64UrlToBuffer(item.id);
    const credential = await navigator.credentials.create({ publicKey: options });
    const result = await requestJson("/api/auth/passkeys/register/verify", {
      method: "POST",
      body: JSON.stringify({
        name: $("#auth-passkey-name").value.trim(),
        credential: serializeAttestation(credential),
      }),
    });
    renderPasskeys(result.passkeys || []);
    state.auth.status.has_passkeys = true;
    $("#auth-passkey-status").textContent = "通行密钥已注册。";
  } catch (error) {
    $("#auth-passkey-status").textContent = error.message || "通行密钥注册失败。";
  }
}

export async function removePasskey(id) {
  try {
    const result = await requestJson("/api/auth/passkeys/remove", {
      method: "POST",
      body: JSON.stringify({ id }),
    });
    renderPasskeys(result.passkeys || []);
    state.auth.status.has_passkeys = Boolean(result.passkeys?.length);
  } catch (error) {
    $("#auth-passkey-status").textContent = error.message;
  }
}

export async function rotateServiceApiKey() {
  try {
    const result = await requestJson("/api/auth/api-key/rotate", {
      method: "POST",
      body: "{}",
    });
    $("#auth-api-key-once").value = result.api_key;
    hideSecretField($("#auth-api-key-once"));
    $("#auth-api-key-result").hidden = false;
    $("#auth-api-key-status").textContent = "API key 已轮换。旧 key 已撤销；新 key 只显示这一次。";
  } catch (error) {
    $("#auth-api-key-status").textContent = error.message;
  }
}

export async function copyServiceApiKey() {
  const input = $("#auth-api-key-once");
  try {
    await navigator.clipboard.writeText(input.value);
  } catch (_error) {
    input.focus();
    input.select();
    document.execCommand("copy");
  }
  showToast("API key 已复制");
}
