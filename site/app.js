// Free Game 網站 — 單頁應用（原生 JS，無建置）
// 資料來源：同站 Worker（/api）；登入：Chi Auth（PKCE）；樣式：chi-system + fg.css。
//
// 相對舊版的三處邏輯修正：
//  1. ?game= 聚焦只在初次渲染執行一次（舊版每次渲染都會捲回該卡片）。
//  2. /api/config 讀不到不再擋清單：只關標記功能，遊戲照常顯示。
//  3. 登入 token 存 sessionStorage（分頁內有效、關分頁清除），重新整理不再掉登入；
//     登入回來後多一次 render，標記按鈕文字才會從「登入並標記已領取」更新過來。
// 其餘：請求加 15 秒逾時；載入／空／錯誤狀態改用 chi-system 的 .chi-state；
// 錯誤狀態附「再試一次」按鈕；頁尾版本由 version.json（CI 產生）填入。
// 領取狀態與封面改讀 canonical schema 欄位 claim_status / cover_image_url
// （舊版讀不存在的 claimed / cover_url，導致全部顯示未領取、封面永遠空白；
//  已領取的遊戲再標記時 Worker 不寫入、不產生 commit，畫面卻顯示成功）。
// 本站獨立：header 與頁尾不設跨站導覽；登入按鈕手機版只顯示「登入」。
"use strict";

const API = "/api";
const AUTH = "https://auth.chi.qzz.io";
const FETCH_TIMEOUT_MS = 15000;
const TOKEN_KEY = "fg_access_token";
const TOKEN_EXPIRY_KEY = "fg_access_token_expires_at";
const PENDING_CLAIM_KEY = "fg_pending_claim";
const PKCE_VERIFIER_KEY = "fg_pkce_verifier";
const OAUTH_STATE_KEY = "fg_oauth_state";

const state = {
  games: [],
  page: 1,
  viewMode: "grid",
  accessToken: null,
  accessTokenExpiresAt: 0,
  claimEnabled: false,
  configOk: false,
  authClientId: null,
  didFocusGame: false,
};

// ---------- 小工具 ----------

function $(id) {
  return document.getElementById(id);
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// 計數數字滾動（chi-system v2.2.0 ChiNumber）：有載 motion.js 就逐位滾動，
// 沒載到就退回純數字；計數口徑不變，reduced-motion 由 motion.js 直接顯示。
function setCount(node, value, label) {
  if (window.ChiNumber) window.ChiNumber.set(node, value, { label: label || String(value) });
  else node.textContent = String(value);
}

function say(message) {
  $("notice").textContent = message || "";
}

// 領取狀態以 canonical schema 的 claim_status 為準（"unclaimed" / "claimed"）。
function isClaimed(game) {
  return game.claim_status === "claimed";
}

function parseDate(value) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

// 截止狀態一律配文字，不只靠顏色：已過期用 danger、24 小時內用 warning、
// 一週內用 info、較久用 success；沒有可靠截止時間就明說未提供，不猜日期。
function offerStatus(game, now = Date.now()) {
  const deadline = parseDate(game.offer_end_at);
  if (!deadline) {
    return { kind: "unknown", label: "截止時間未提供", deadline: null };
  }
  const remainingMs = deadline.getTime() - now;
  if (remainingMs <= 0) {
    return { kind: "expired", label: "已過期", deadline };
  }
  const remainingMinutes = Math.ceil(remainingMs / 60000);
  if (remainingMinutes < 60) {
    return {
      kind: "warning",
      label: `剩餘 ${remainingMinutes} 分鐘`,
      deadline,
    };
  }
  const remainingHours = Math.floor(remainingMinutes / 60);
  if (remainingHours < 24) {
    const minutes = remainingMinutes % 60;
    return {
      kind: "warning",
      label: minutes
        ? `剩餘 ${remainingHours} 小時 ${minutes} 分鐘`
        : `剩餘 ${remainingHours} 小時`,
      deadline,
    };
  }
  const remainingDays = Math.floor(remainingHours / 24);
  const hours = remainingHours % 24;
  return {
    kind: remainingDays <= 7 ? "info" : "success",
    label: hours
      ? `剩餘 ${remainingDays} 天 ${hours} 小時`
      : `剩餘 ${remainingDays} 天`,
    deadline,
  };
}

function renderOfferStatus(game) {
  const status = offerStatus(game);
  const node = element(
    "p",
    `game-card__offer game-card__offer--${status.kind}`
  );
  node.append(element("span", "game-card__offer-dot"));
  node.append(document.createTextNode(status.label));
  if (status.deadline) {
    node.dataset.offerEndAt = status.deadline.toISOString();
    node.title = `免費截止 ${status.deadline.toLocaleString("zh-TW", {
      timeZone: "Asia/Taipei",
      dateStyle: "medium",
      timeStyle: "short",
    })}（台灣時間）`;
  }
  return node;
}

function refreshOfferStatuses() {
  document.querySelectorAll("[data-offer-end-at]").forEach((node) => {
    const status = offerStatus({ offer_end_at: node.dataset.offerEndAt });
    node.className = `game-card__offer game-card__offer--${status.kind}`;
    const text = node.lastChild;
    if (text) text.textContent = status.label;
  });
}

// 登入按鈕有長短兩種文字（手機版只顯示短的），改文字時兩邊一起改。
function setLoginLabel(fullLabel, shortLabel) {
  const loginButton = $("login");
  const full = loginButton.querySelector(".fg-login__full");
  const short = loginButton.querySelector(".fg-login__short");
  if (full) full.textContent = fullLabel;
  if (short) short.textContent = shortLabel;
}

function b64url(bytes) {
  return btoa(String.fromCharCode(...new Uint8Array(bytes)))
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replace(/=+$/g, "");
}

async function digest(value) {
  return b64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value)));
}

function safeLink(url) {
  return typeof url === "string" && /^https:\/\//.test(url) ? url : null;
}

async function fetchJson(url, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), options.timeoutMs || FETCH_TIMEOUT_MS);
  try {
    const response = await fetch(url, { ...options, signal: controller.signal });
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    if (!response.ok) {
      throw new Error((data && data.error) || `請求失敗（${response.status}）`);
    }
    if (data === null) throw new Error("回應格式不正確");
    return data;
  } catch (error) {
    if (error.name === "AbortError") throw new Error("請求逾時，請再試一次。");
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

// ---------- 登入（Chi Auth，PKCE） ----------

function saveToken(token, expiresInSeconds) {
  state.accessToken = token;
  state.accessTokenExpiresAt = Date.now() + Number(expiresInSeconds || 600) * 1000;
  try {
    sessionStorage.setItem(TOKEN_KEY, token);
    sessionStorage.setItem(TOKEN_EXPIRY_KEY, String(state.accessTokenExpiresAt));
  } catch {
    // sessionStorage 不可用時只留記憶體，重新整理需重登
  }
}

function clearToken() {
  state.accessToken = null;
  state.accessTokenExpiresAt = 0;
  try {
    sessionStorage.removeItem(TOKEN_KEY);
    sessionStorage.removeItem(TOKEN_EXPIRY_KEY);
  } catch {
    // 忽略
  }
}

function restoreToken() {
  try {
    const token = sessionStorage.getItem(TOKEN_KEY);
    const expiresAt = Number(sessionStorage.getItem(TOKEN_EXPIRY_KEY) || 0);
    if (token && expiresAt > Date.now()) {
      state.accessToken = token;
      state.accessTokenExpiresAt = expiresAt;
      return true;
    }
  } catch {
    // 忽略
  }
  clearToken();
  return false;
}

function readPendingClaim() {
  try {
    const pendingId = sessionStorage.getItem(PENDING_CLAIM_KEY);
    if (pendingId) sessionStorage.removeItem(PENDING_CLAIM_KEY);
    return pendingId;
  } catch {
    return null;
  }
}

async function login() {
  if (!state.authClientId) {
    say("Chi Auth 尚未完成應用設定。");
    return;
  }
  const verifier = b64url(crypto.getRandomValues(new Uint8Array(48)));
  const oauthState = b64url(crypto.getRandomValues(new Uint8Array(24)));
  try {
    sessionStorage.setItem(PKCE_VERIFIER_KEY, verifier);
    sessionStorage.setItem(OAUTH_STATE_KEY, oauthState);
  } catch {
    say("瀏覽器不允許儲存登入狀態，請檢查設定後再試。");
    return;
  }
  const params = new URLSearchParams({
    response_type: "code",
    client_id: state.authClientId,
    redirect_uri: location.origin + "/",
    code_challenge: await digest(verifier),
    code_challenge_method: "S256",
    state: oauthState,
  });
  location.href = AUTH + "/api/authorize?" + params.toString();
}

async function finishLogin() {
  const params = new URLSearchParams(location.search);
  const code = params.get("code");
  if (!code || !state.authClientId) return;
  const oauthState = params.get("state");
  let verifier = null;
  let expectedState = null;
  try {
    verifier = sessionStorage.getItem(PKCE_VERIFIER_KEY);
    expectedState = sessionStorage.getItem(OAUTH_STATE_KEY);
    sessionStorage.removeItem(PKCE_VERIFIER_KEY);
    sessionStorage.removeItem(OAUTH_STATE_KEY);
  } catch {
    // 忽略
  }
  if (!oauthState || oauthState !== expectedState || !verifier) {
    say("登入驗證失敗，請重新登入。");
    return;
  }
  try {
    const data = await fetchJson(
      AUTH + "/api/token?client_id=" + encodeURIComponent(state.authClientId),
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          client_id: state.authClientId,
          code,
          redirect_uri: location.origin + "/",
          code_verifier: verifier,
        }),
      }
    );
    saveToken(data.access_token, data.expires_in);
    history.replaceState({}, "", location.pathname + location.hash);
    setLoginLabel("已登入 Chi Auth", "已登入");
    say("登入成功，可以手動標記領取狀態。");
  } catch (error) {
    say(error.message);
  }
}

// ---------- 資料載入 ----------

async function loadConfig() {
  try {
    const config = await fetchJson(API + "/config");
    state.authClientId = config.auth_client_id;
    state.claimEnabled = Boolean(config.claim_enabled);
    state.configOk = true;
    if (!state.authClientId) {
      $("login").disabled = true;
      setLoginLabel("Chi Auth 尚未設定", "未設定");
    }
  } catch {
    // 設定讀不到不擋清單：只關標記功能，讓使用者至少能看遊戲
    state.claimEnabled = false;
    state.configOk = false;
    $("login").disabled = true;
    say("網站設定讀取失敗，標記功能暫停，遊戲清單仍可瀏覽。");
  }
}

async function loadGames() {
  const gamesEl = $("games");
  gamesEl.replaceChildren(renderState("loading"));
  $("summary").textContent = "正在讀取遊戲資料…";
  try {
    const result = await fetchJson(API + "/games");
    if (!result.games) throw new Error("無法讀取遊戲資料");
    state.games = result.games;
    populatePlatforms();
    render();
  } catch (error) {
    $("summary").textContent = "目前無法載入資料";
    gamesEl.replaceChildren(renderState("error", error.message));
    say(error.message);
  }
}

async function loadVersion() {
  try {
    const data = await fetchJson("version.json", { timeoutMs: 5000 });
    if (data && data.version) {
      $("fg-version").textContent = "版本 v" + data.version;
    }
  } catch {
    // 版本顯示非關鍵，失敗就留預設文字
  }
}

// ---------- 篩選與渲染 ----------

function filteredGames() {
  const keyword = $("search").value.trim().toLowerCase();
  const status = document.querySelector("#status-filter .fg-chip.is-active")?.dataset.status || "all";
  const platform = document.querySelector("#platform-filter .fg-chip.is-active")?.dataset.platform || "all";
  return state.games.filter((game) => {
    if (keyword && !String(game.title || "").toLowerCase().includes(keyword)) return false;
    if (status === "claimed" && !isClaimed(game)) return false;
    if (status === "unclaimed" && isClaimed(game)) return false;
    if (platform !== "all" && game.platform !== platform) return false;
    return true;
  });
}

function claimBadge(game) {
  const badge = element("span", "chi-badge " + (isClaimed(game) ? "chi-badge--success" : "chi-badge--warning"));
  badge.append(element("span", "chi-badge__dot"));
  badge.append(document.createTextNode(isClaimed(game) ? "已領取" : "尚未領取"));
  return badge;
}

function buildCard(game) {
  const card = element("article", "game-card");
  card.id = "game-" + game.id;

  const coverUrl = game.cover_image_url || game.cover_url;
  const coverLink = safeLink(game.store_url) || safeLink(game.article_url);
  if (coverUrl && coverLink) {
    const media = element("a", "game-card__media");
    media.href = coverLink;
    media.target = "_blank";
    media.rel = "noopener";
    media.setAttribute("aria-label", `前往 ${game.title}`);
    const cover = element("img", "game-card__cover");
    cover.src = coverUrl;
    cover.alt = "";
    cover.loading = "lazy";
    media.append(cover);
    card.append(media);
  } else {
    card.append(element("div", "game-card__media"));
  }

  const content = element("div", "game-card__content");

  const topline = element("div", "game-card__topline");
  topline.append(element("span", "game-card__platform", String(game.platform || "")));
  topline.append(claimBadge(game));
  content.append(topline);

  content.append(element("h3", "game-card__title", game.title));

  const added = parseDate(game.added_at);
  const addedDate = added ? added.toLocaleDateString("zh-TW") : "";
  const deadline = parseDate(game.offer_end_at);
  const offerEnd = deadline
    ? deadline.toLocaleString("zh-TW", {
        timeZone: "Asia/Taipei",
        dateStyle: "medium",
        timeStyle: "short",
      })
    : "";
  const dateText = offerEnd
    ? addedDate
      ? `新增 ${addedDate} · 免費截止 ${offerEnd}`
      : `免費截止 ${offerEnd}`
    : addedDate
      ? `新增 ${addedDate}`
      : "";
  if (dateText) content.append(element("p", "game-card__date", dateText));
  content.append(renderOfferStatus(game));

  const actions = element("div", "game-card__actions");
  const storeLink = safeLink(game.store_url);
  if (storeLink) {
    const link = element("a", "chi-btn chi-btn--secondary game-card__link", "前往商店");
    link.href = storeLink;
    link.target = "_blank";
    link.rel = "noopener";
    actions.append(link);
  }
  const articleLink = safeLink(game.article_url);
  if (articleLink) {
    const link = element("a", "chi-btn chi-btn--secondary game-card__link", "查看介紹");
    link.href = articleLink;
    link.target = "_blank";
    link.rel = "noopener";
    actions.append(link);
  }
  if (state.claimEnabled && state.accessToken && Date.now() < state.accessTokenExpiresAt) {
    const hideButton = element("button", "chi-btn chi-btn--secondary game-card__link game-card__hide", "刪除");
    hideButton.type = "button";
    hideButton.addEventListener("click", () => deleteGame(game, hideButton));
    actions.append(hideButton);
  }
  content.append(actions);

  if (isClaimed(game)) {
    const note = game.claim_source === "fgc" ? "FGC 自動同步：已領取" : "已手動標記領取";
    content.append(element("p", "game-card__claim-note", note));
  } else {
    const claimButton = element(
      "button",
      "chi-btn chi-btn--primary game-card__claim",
      state.claimEnabled ? (state.accessToken ? "標記已領取" : "登入並標記已領取") : "標記已領取"
    );
    claimButton.type = "button";
    claimButton.disabled = !state.claimEnabled;
    claimButton.addEventListener("click", () => markClaimed(game, claimButton));
    content.append(claimButton);
  }

  card.append(content);
  return card;
}

function renderPagination(totalPages) {
  const nav = $("pagination");
  nav.replaceChildren();
  if (totalPages <= 1) return;
  const add = (label, target, disabled = false, active = false) => {
    const button = element("button", "chi-btn chi-btn--secondary" + (active ? " is-active" : ""), label);
    button.type = "button";
    button.disabled = disabled;
    button.setAttribute(
      "aria-label",
      label === "‹" ? "上一頁" : label === "›" ? "下一頁" : "第 " + label + " 頁"
    );
    if (active) button.setAttribute("aria-current", "page");
    button.addEventListener("click", () => {
      state.page = target;
      render();
    });
    nav.append(button);
  };
  add("‹", state.page - 1, state.page === 1);
  let start = Math.max(1, Math.min(state.page - 2, totalPages - 4));
  let end = Math.min(totalPages, start + 4);
  if (start > 1) {
    add("1", 1, false, state.page === 1);
    if (start > 2) nav.append(element("span", "fg-pagination__info", "…"));
  }
  for (let page = start; page <= end; page++) add(String(page), page, false, page === state.page);
  if (end < totalPages) {
    if (end < totalPages - 1) nav.append(element("span", "fg-pagination__info", "…"));
    add(String(totalPages), totalPages, false, state.page === totalPages);
  }
  add("›", state.page + 1, state.page === totalPages);
}

function renderState(kind, message) {
  const wrap = element("div", "chi-state");
  wrap.setAttribute("role", kind === "error" ? "alert" : "status");
  if (kind === "loading") wrap.setAttribute("aria-busy", "true");
  if (kind === "loading") {
    const spinner = element("div", "chi-spinner");
    spinner.setAttribute("role", "status");
    spinner.setAttribute("aria-label", "載入中");
    spinner.style.margin = "0 auto 16px";
    wrap.append(spinner);
    wrap.append(element("h3", "chi-state__title", "載入中"));
    wrap.append(element("p", "chi-state__desc", "正在取得資料，請稍候。"));
  } else if (kind === "empty") {
    wrap.append(element("h3", "chi-state__title", "沒有符合條件的遊戲"));
    wrap.append(element("p", "chi-state__desc", message || "調整篩選條件，或等新遊戲上架。"));
  } else if (kind === "error") {
    wrap.append(element("h3", "chi-state__title", "載入失敗"));
    wrap.append(element("p", "chi-state__desc", message || "網路發生問題，請檢查連線後再試一次。"));
    const action = element("div", "chi-state__action");
    const retry = element("button", "chi-btn chi-btn--secondary", "再試一次");
    retry.type = "button";
    retry.dataset.fgRetry = "";
    action.append(retry);
    wrap.append(action);
  }
  return wrap;
}

function focusGameOnce() {
  if (state.didFocusGame) return;
  state.didFocusGame = true;
  const focusId = new URLSearchParams(location.search).get("game");
  if (!focusId) return;
  const target = document.getElementById("game-" + focusId);
  if (!target) return;
  target.classList.add("focused");
  target.scrollIntoView({ behavior: "smooth", block: "center" });
}

function render() {
  updateFilterCounts();
  const filtered = filteredGames();
  const pageSizeValue = $("page-size").value;
  const size = pageSizeValue === "all" ? Math.max(1, filtered.length) : Number(pageSizeValue);
  const totalPages = Math.max(1, Math.ceil(filtered.length / size));
  state.page = Math.min(state.page, totalPages);
  const pageGames = filtered.slice((state.page - 1) * size, state.page * size);
  const summary = $("summary");
  let summaryCount = summary.querySelector(".fg-summary__count");
  if (!summaryCount) {
    summary.textContent = "共 ";
    summaryCount = element("span", "fg-summary__count");
    summary.append(summaryCount, document.createTextNode(" 筆遊戲"));
  }
  setCount(summaryCount, filtered.length, filtered.length + " 筆遊戲");
  const gamesEl = $("games");
  gamesEl.replaceChildren();
  gamesEl.className = state.viewMode === "list" ? "fg-list" : "fg-grid";
  if (!pageGames.length) {
    gamesEl.append(renderState("empty", filtered.length ? "沒有符合條件的遊戲。" : "目前還沒有遊戲資料。"));
  } else {
    pageGames.forEach((game) => gamesEl.append(buildCard(game)));
  }
  renderPagination(totalPages);
  focusGameOnce();
}

function populatePlatforms() {
  const platforms = [...new Set(state.games.map((game) => game.platform).filter(Boolean))].sort();
  const group = $("platform-filter");
  group.querySelectorAll("[data-platform]:not([data-platform='all'])").forEach((chip) => chip.remove());
  platforms.forEach((platform) => {
    const chip = element("button", "fg-chip");
    chip.append(document.createTextNode(platform));
    const count = element("span", "fg-chip__count");
    count.dataset.platformCount = platform;
    chip.append(count);
    chip.type = "button";
    chip.dataset.platform = platform;
    chip.setAttribute("aria-pressed", "false");
    group.append(chip);
  });
  updateFilterCounts();
}

// 篩選膠囊計數一律由目前實際資料算，領取／刪除後 render 時跟著更新。
function updateFilterCounts() {
  const claimed = state.games.filter(isClaimed).length;
  const statusCounts = { all: state.games.length, claimed, unclaimed: state.games.length - claimed };
  document.querySelectorAll("[data-status-count]").forEach((node) => {
    const value = statusCounts[node.dataset.statusCount];
    if (value === undefined) node.textContent = "";
    else setCount(node, value, value + " 款遊戲");
  });
  const platformCounts = new Map();
  state.games.forEach((game) => {
    if (game.platform) platformCounts.set(game.platform, (platformCounts.get(game.platform) || 0) + 1);
  });
  document.querySelectorAll("[data-platform-count]").forEach((node) => {
    const key = node.dataset.platformCount;
    const value = key === "all" ? state.games.length : platformCounts.get(key) || 0;
    setCount(node, value, value + " 款遊戲");
  });
}

function setView(mode) {
  state.viewMode = mode;
  $("view-grid").classList.toggle("is-active", mode === "grid");
  $("view-grid").setAttribute("aria-pressed", String(mode === "grid"));
  $("view-list").classList.toggle("is-active", mode === "list");
  $("view-list").setAttribute("aria-pressed", String(mode === "list"));
  render();
}

function setupControls() {
  $("search").addEventListener("input", () => {
    state.page = 1;
    render();
  });
  $("page-size").addEventListener("change", () => {
    state.page = 1;
    render();
  });
  const bindChips = (groupId) => {
    $(groupId).addEventListener("click", (event) => {
      const chip = event.target.closest("button");
      if (!chip) return;
      $(groupId).querySelectorAll("button").forEach((button) => {
        button.classList.remove("is-active");
        button.setAttribute("aria-pressed", "false");
      });
      chip.classList.add("is-active");
      chip.setAttribute("aria-pressed", "true");
      state.page = 1;
      render();
    });
  };
  bindChips("status-filter");
  bindChips("platform-filter");
  $("view-grid").addEventListener("click", () => setView("grid"));
  $("view-list").addEventListener("click", () => setView("list"));
  $("login").addEventListener("click", login);
  $("games").addEventListener("click", (event) => {
    if (event.target.closest("[data-fg-retry]")) {
      state.page = 1;
      loadGames();
    }
  });
}

// ---------- 刪除遊戲（以永久排除紀錄阻止網站與通知重新出現） ----------

async function deleteGame(game, button) {
  if (!state.accessToken || Date.now() >= state.accessTokenExpiresAt) {
    say("登入狀態已過期，請重新登入後再操作。");
    clearToken();
    render();
    return;
  }
  if (!window.confirm(`確定要刪除「${game.title}」嗎？\n刪除後會從網站清單移除，並停止所有後續 Discord 通知。來源紀錄會保留作為刪除標記，避免同步後重新出現。`)) return;
  button.disabled = true;
  button.textContent = "處理中…";
  try {
    await fetchJson(API + "/games/" + encodeURIComponent(game.id) + "/hide", {
      method: "DELETE",
      headers: { Authorization: "Bearer " + state.accessToken },
    });
    state.games = state.games.filter((item) => item.id !== game.id);
    state.page = 1;
    say(`已刪除「${game.title}」，後續 Discord 通知也會停止。`);
    render();
  } catch (error) {
    say(error.message);
    render();
  }
}

// ---------- 手動標記領取 ----------

async function markClaimed(game, button) {
  if (!state.claimEnabled) {
    say("目前尚未設定 GitHub 寫入權限。");
    return;
  }
  if (!state.accessToken || Date.now() >= state.accessTokenExpiresAt) {
    clearToken();
    try {
      sessionStorage.setItem(PENDING_CLAIM_KEY, game.id);
    } catch {
      // 忽略
    }
    login();
    return;
  }
  try {
    if (button) {
      button.disabled = true;
      button.textContent = "標記中…";
    }
    const data = await fetchJson(API + "/games/" + encodeURIComponent(game.id) + "/claim", {
      method: "POST",
      headers: {
        Authorization: "Bearer " + state.accessToken,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({}),
    });
    const updated = data.game || {};
    game.claim_status = "claimed";
    game.claimed_at = updated.claimed_at;
    game.claim_source = updated.claim_source;
    say("已標記為領取。");
    render();
  } catch (error) {
    say(error.message);
    render();
  }
}

// ---------- 啟動 ----------

async function init() {
  setupControls();
  window.setInterval(refreshOfferStatuses, 60000);
  if (restoreToken()) {
    setLoginLabel("已登入 Chi Auth", "已登入");
  }
  loadVersion();
  await loadConfig();
  await loadGames();
  await finishLogin();
  if (state.accessToken) {
    render();
    const pendingId = readPendingClaim();
    if (pendingId) {
      const game = state.games.find((item) => item.id === pendingId);
      if (game) await markClaimed(game, null);
    }
  }
  if (state.configOk && !state.claimEnabled) {
    say("目前尚未設定 GitHub 寫入權限，手動標記暫時不可用。");
  }
}

init();
