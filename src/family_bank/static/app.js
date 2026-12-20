"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const rows = [...document.querySelectorAll("tbody tr")];
const activity = $("#activity");
const picker = $("#avatar-picker");
const avatarForm = $("#avatar-form");
const avatarSave = $(".primary", avatarForm);
const avatarChoices = $("fieldset", avatarForm);
const parentDialog = $("#parent");
const login = $("#login");
const transfer = $("#transfer");
const childInputs = [...transfer.querySelectorAll('input[name="child"]')];
const selectAll = $("#select-all");
const settings = $("#settings");
const tools = $("#parent-tools");
const rate = $("#rate");
const accountRates = [...settings.querySelectorAll("input[data-child]")];
const setupCode = new URLSearchParams(location.hash.slice(1)).get("setup");
if (setupCode) history.replaceState(null, "", location.pathname);

let accounts = rows.map(row => ({
  id: row.dataset.id, name: $(".identity span", row).textContent,
  balance: Number(row.dataset.balance), avatar: row.dataset.avatar,
  next_saturday: row.dataset.nextSaturday, expected_interest: Number(row.dataset.expectedInterest)
}));
let masked = false;
let toastTimer;
let session;
let expiry;
let setup = setupCode;
let refreshVersion = 0;
let receipt;
let activityChild;
let editingChild;
let lastItem;
let historyVersion = 0;
let settingsVersion = 0;
let savedRates;

async function request(path, data, token) {
  const options = {headers: {}};
  if (data) {
    options.method = "POST";
    options.body = JSON.stringify(data);
    options.headers["Content-Type"] = "application/json";
  }
  if (token) options.headers.Authorization = "Bearer " + token;
  let response;
  try {
    response = await fetch("api/" + path, options);
  } catch {
    throw new Error("אין חיבור לשרת. בדקו את החיבור ונסו שוב.");
  }
  if (response.status === 204) return;
  const result = await response.json().catch(() => null);
  if (!response.ok || !result) {
    const error = new Error(result?.error || "אירעה שגיאה. נסו שוב.");
    error.status = response.status;
    throw error;
  }
  return result;
}

function notice(message) {
  const element = $("#notice");
  clearTimeout(toastTimer);
  element.textContent = message;
  element.hidden = false;
  toastTimer = setTimeout(() => element.hidden = true, 4000);
}

function format(value) {
  return (value / 100).toLocaleString("en-US", {
    minimumFractionDigits: value % 100 ? 2 : 0, maximumFractionDigits: 2
  });
}

function setMoney(container, value, hide = masked) {
  const text = format(value);
  const length = text.length;
  container.dataset.size = hide ? "short" : length > 8 ? "long" : length > 4 ? "medium" : "short";
  $(".currency", container).hidden = hide;
  $("bdi", container).textContent = hide ? "•••" : text;
}

function getAccount(id) {
  return accounts.find(item => item.id === id);
}

function renderAvatars() {
  if (picker.open && !avatarChoices.disabled) {
    avatarSave.disabled = avatarForm.elements.avatar.value === getAccount(editingChild).avatar;
  }
  document.querySelectorAll("img[data-avatar-for]").forEach(image => {
    const item = getAccount(image.dataset.avatarFor);
    const path = "static/art/" + item.avatar + ".svg";
    if (image.getAttribute("src") !== path) image.src = path;
  });
}

function renderAccountSummary(item) {
  setMoney($("#current"), item.balance);
  setMoney($("#forecast-amount"), item.expected_interest);
  const date = $("#forecast-date");
  date.dateTime = item.next_saturday;
  date.textContent = item.next_saturday.split("-").reverse().join(".");
}

function renderBalances() {
  renderAvatars();
  if (!settings.hidden && savedRates) previewRates();
  setMoney($("#total"), accounts.reduce((sum, item) => sum + item.balance, 0));
  const saturday = accounts[0].next_saturday;
  const date = $("#table-forecast-date");
  date.dateTime = saturday;
  date.textContent = saturday.slice(8) + "." + saturday.slice(5, 7);
  for (const row of rows) {
    const item = getAccount(row.dataset.id);
    setMoney($(".balance", row), item.balance);
    setMoney($(".interest", row), item.expected_interest);
  }
  if (activityChild) renderAccountSummary(getAccount(activityChild));
  renderTransferSummary();
}

async function refresh() {
  const version = ++refreshVersion;
  try {
    const result = await request("accounts");
    if (version === refreshVersion) {
      accounts = result;
      renderBalances();
    }
  } catch (error) {
    if (document.visibilityState === "visible") notice(error.message);
  }
}

function updateEye(button, hidden, label) {
  $("use", button).setAttribute("href", hidden ? "#hidden-eye" : "#eye");
  button.setAttribute("aria-label", label);
  button.title = label;
}

$("#privacy").onclick = event => {
  masked = !masked;
  document.body.classList.toggle("masked", masked);
  event.currentTarget.setAttribute("aria-pressed", String(masked));
  updateEye(event.currentTarget, masked, masked ? "הצגת יתרות" : "הסתרת יתרות");
  renderBalances();
};

function openHistory(id) {
  activityChild = id;
  const item = getAccount(id);
  $(".big-icon", activity).hidden = !!item;
  $(".avatar", activity).hidden = !item;
  $("#edit-avatar").hidden = !item;
  $("#account-summary").hidden = !item;
  $("#activity-title").textContent = item ? "החשבון של " + item.name : "היסטוריית פעולות";
  if (item) {
    $(".avatar", activity).dataset.avatarFor = id;
    renderAvatars();
    renderAccountSummary(item);
  }
  $("#entries").replaceChildren();
  $("#more").hidden = true;
  lastItem = undefined;
  activity.showModal();
  activity.scrollTop = 0;
  loadEntries();
  refresh();
}

function ledgerEntry(item) {
  const child = getAccount(item.child);
  const line = document.createElement("div");
  line.className = "entry";
  const avatar = $('tr[data-id="' + item.child + '"] img').cloneNode();
  const info = document.createElement("div");
  const title = document.createElement("b");
  const interest = item.kind === "interest";
  const label = interest ? "ריבית שבועית" : item.change > 0 ? "הפקדה" : "משיכה";
  title.textContent = label + (activityChild ? "" : " · " + child.name);
  info.append(title);
  if (interest) {
    const calculation = document.createElement("p");
    calculation.textContent = item.rate_bp / 100 + "%" +
      (masked ? "" : " על יתרה של " + format(item.opening_balance) + " ₪");
    info.append(calculation);
  } else if (item.note) {
    const note = document.createElement("p");
    note.className = "transaction-note";
    note.dir = "auto";
    note.textContent = item.note;
    info.append(note);
  }
  const date = document.createElement("time");
  const when = new Date(item.created * 1000);
  date.dateTime = when.toISOString();
  date.textContent = when.toLocaleString("he-IL", {dateStyle: "short", timeStyle: "short", timeZone: "Asia/Jerusalem"});
  info.append(date);
  const amount = document.createElement("span");
  amount.className = item.change > 0 ? "delta" : "delta negative";
  amount.textContent = masked ? "•••" : (item.change > 0 ? "+" : "−") + format(Math.abs(item.change)) + " ₪";
  line.append(avatar, info, amount);
  return line;
}

async function loadEntries() {
  const version = ++historyVersion;
  const query = new URLSearchParams();
  if (activityChild) query.set("child", activityChild);
  if (lastItem) query.set("before", lastItem);
  $("#more").disabled = true;
  const list = $("#entries");
  try {
    const {items, more} = await request("history?" + query);
    if (version !== historyVersion) return;
    if (!items.length && !lastItem) {
      list.innerHTML = '<div class="empty"><svg class="icon" aria-hidden="true"><use href="#history"/></svg>' +
        '<strong>עדיין אין פעולות</strong>הפקדות, משיכות וזיכויי ריבית יופיעו כאן.</div>';
    }
    items.forEach(item => list.append(ledgerEntry(item)));
    lastItem = items.at(-1)?.id;
    $("#more").hidden = !more;
    $("#more").textContent = "פעולות קודמות";
  } catch (error) {
    if (version !== historyVersion) return;
    $("#more").textContent = "טעינה מחדש";
    $("#more").hidden = false;
  } finally {
    if (version === historyVersion) $("#more").disabled = false;
  }
}

$("#more").onclick = loadEntries;
$("#all-history").onclick = () => openHistory();
rows.forEach(row => {
  row.onclick = () => openHistory(row.dataset.id);
  $(".choose-avatar", row).onclick = event => {
    event.stopPropagation();
    openAvatarPicker(row.dataset.id);
  };
});

function previewAvatar() {
  const choice = $("input:checked", avatarForm);
  $("#avatar-preview").src = $("img", choice.parentElement).src;
  $("#avatar-name").textContent = choice.getAttribute("aria-label");
  avatarSave.disabled = choice.value === getAccount(editingChild).avatar;
  feedback(avatarForm);
}

function openAvatarPicker(id) {
  const item = getAccount(id);
  editingChild = id;
  $("#picker-title").textContent = "האווטאר של " + item.name;
  avatarForm.elements.avatar.value = item.avatar;
  previewAvatar();
  picker.showModal();
  picker.scrollTop = 0;
  $("input:checked", avatarForm).focus({preventScroll: true});
}

$("#edit-avatar").onclick = () => openAvatarPicker(activityChild);
$(".secondary", avatarForm).onclick = () => picker.close();
avatarForm.onchange = previewAvatar;
avatarForm.onsubmit = async event => {
  event.preventDefault();
  if (avatarSave.disabled || avatarChoices.disabled) return;
  const child = editingChild;
  const avatar = avatarForm.elements.avatar.value;
  avatarSave.disabled = true;
  avatarChoices.disabled = true;
  avatarSave.textContent = "שמירה…";
  try {
    const result = await request("avatar", {child, avatar});
    ++refreshVersion;
    const item = getAccount(result.child);
    item.avatar = result.avatar;
    renderAvatars();
    if (editingChild === child) picker.close();
    if (!activity.open && !picker.open) notice("האווטאר של " + item.name + " נשמר");
  } catch (error) {
    if (editingChild === child && picker.open) feedback(avatarForm, error.message);
    else notice(error.message);
  } finally {
    avatarChoices.disabled = false;
    avatarSave.textContent = "שמירת הבחירה";
    avatarSave.disabled = avatarForm.elements.avatar.value === getAccount(editingChild).avatar;
  }
};

function feedback(form, message = "", success = false) {
  const status = $(".feedback", form);
  status.classList.toggle("success", success);
  status.textContent = message;
}

function setPasswordVisible(visible) {
  $("#password").type = visible ? "text" : "password";
  updateEye($("#show"), visible, visible ? "הסתרת הסיסמה" : "הצגת הסיסמה");
}

function openParent() {
  $("#parent-title").textContent = setup ? "הגדרת סיסמת הורים" : "כניסת הורים";
  $(".intro", login).textContent = setup
    ? "בחרו קוד בן 4 ספרות או סיסמה של 8 תווים לפחות."
    : "כדי לבצע פעולות בחשבונות, הזינו את סיסמת ההורים.";
  $("#password").autocomplete = setup ? "new-password" : "current-password";
  $("#confirm-group").hidden = !setup;
  $("#confirm").required = !!setup;
  $(".primary", login).textContent = setup ? "שמירה וכניסה" : "כניסה";
  setPasswordVisible(false);
  login.hidden = false;
  tools.hidden = true;
  transfer.hidden = true;
  feedback(login);
  parentDialog.showModal();
  $("#password").focus();
}

function lock() {
  clearTimeout(expiry);
  if (session) request("logout", {}, session).catch(() => {});
  session = undefined;
  login.reset();
  transfer.reset();
  ++settingsVersion;
  settings.hidden = true;
  $("#show-transfer").disabled = false;
  showRates(null);
  tools.hidden = true;
  feedback(transfer);
  transfer.hidden = true;
  receipt = undefined;
}

$("#parents").onclick = openParent;
$("#show").onclick = () => setPasswordVisible($("#password").type === "password");
for (const dialog of [activity, parentDialog, picker]) {
  $(".dismiss", dialog).onclick = () => dialog.close();
  dialog.onclick = event => { if (event.target === dialog) dialog.close(); };
}
$(".exit").onclick = () => parentDialog.close();
parentDialog.onclose = lock;

function switchPanel(showSettings) {
  transfer.hidden = showSettings;
  settings.hidden = !showSettings;
  $("#show-transfer").setAttribute("aria-pressed", String(!showSettings));
  $("#show-settings").setAttribute("aria-pressed", String(showSettings));
  parentDialog.scrollTop = 0;
}

function parseRate(input) {
  const match = /^(\d{1,3})(?:[.,](\d{1,2}))?$/.exec(input.value.trim());
  if (!match) return null;
  const value = Number(match[1]) * 100 + Number((match[2] || "").padEnd(2, "0"));
  return value <= 10000 ? value : null;
}

function previewRates() {
  const base = parseRate(rate);
  rate.setAttribute("aria-invalid", String(!!savedRates && base === null));
  for (const input of accountRates) {
    const row = input.closest(".account-rate");
    const inherited = !input.value.trim();
    const points = inherited ? base : parseRate(input);
    input.placeholder = base === null ? "" : String(base / 100);
    input.setAttribute("aria-invalid", String(!inherited && points === null));
    $(".inherited", row).hidden = !inherited;
    $(".reset-rate", row).hidden = inherited;
    const balance = getAccount(input.dataset.child).balance;
    const credit = Math.floor((balance * points + 5000) / 10000);
    $("small", row).textContent = points === null ? "" : "צפי לזיכוי " + format(credit) + " ₪";
  }
}

function showRates(result) {
  savedRates = result;
  rate.value = result ? String(result.rate_bp / 100) : "";
  $("#next-date").textContent = result ? result.next_saturday.split("-").reverse().join(".") : "…";
  for (const input of accountRates) {
    const value = result?.account_rates[input.dataset.child];
    input.value = value == null ? "" : String(value / 100);
  }
  previewRates();
}

function setSettingsBusy(busy) {
  settings.setAttribute("aria-busy", String(busy));
  for (const field of settings.querySelectorAll("input, button")) field.disabled = busy;
}

function settingsError(error) {
  if (error.status === 401) {
    lock();
    openParent();
    feedback(login, error.message);
  } else {
    feedback(settings, error.message);
  }
}

$("#show-transfer").onclick = () => switchPanel(false);
$("#show-settings").onclick = async () => {
  if (!session || !settings.hidden) return;
  switchPanel(true);
  feedback(settings);
  showRates(null);
  const version = ++settingsVersion;
  setSettingsBusy(true);
  try {
    const result = await request("settings", null, session);
    if (version !== settingsVersion) return;
    showRates(result);
    setSettingsBusy(false);
  } catch (error) {
    if (version === settingsVersion) settingsError(error);
  }
};

settings.oninput = () => {
  feedback(settings);
  previewRates();
};

for (const input of accountRates) {
  $(".reset-rate", input.closest(".account-rate")).onclick = () => {
    input.value = "";
    feedback(settings);
    previewRates();
    input.focus();
  };
}

settings.onsubmit = async event => {
  event.preventDefault();
  if (!session || !savedRates || rate.disabled) return;
  const invalid = [rate, ...accountRates].find(input =>
    (input === rate || input.value.trim()) && parseRate(input) === null);
  if (invalid) {
    feedback(settings, "יש להזין אחוז בין 0 ל־100, עם עד שתי ספרות אחרי הנקודה.");
    invalid.focus();
    return;
  }
  // Send just the edited fields, preserving unrelated changes from another device.
  const changes = {account_rates: {}};
  const base = parseRate(rate);
  if (base !== savedRates.rate_bp) changes.rate_bp = base;
  for (const input of accountRates) {
    const id = input.dataset.child;
    const value = parseRate(input);
    if (value !== (savedRates.account_rates[id] ?? null)) changes.account_rates[id] = value;
  }
  const version = ++settingsVersion;
  setSettingsBusy(true);
  $("#show-transfer").disabled = true;
  try {
    const result = await request("settings", changes, session);
    if (version !== settingsVersion) return;
    showRates(result);
    feedback(settings, "ההגדרות נשמרו. הריבית תחול מהחישוב הבא.", true);
    refresh();
  } catch (error) {
    if (version === settingsVersion) settingsError(error);
  } finally {
    if (version === settingsVersion) {
      setSettingsBusy(false);
      $("#show-transfer").disabled = false;
    }
  }
};

function selectedChildren() {
  return childInputs.filter(input => input.checked).map(input => input.value);
}

function transferAmount() {
  const match = /^(\d{1,7})(?:[.,](\d{1,2}))?$/.exec($("#amount").value.trim());
  return match ? Number(match[1]) * 100 + Number((match[2] || "").padEnd(2, "0")) : 0;
}

function renderTransferSummary() {
  const children = selectedChildren();
  const count = children.length;
  const amount = transferAmount();
  const withdrawal = transfer.elements.type.value === "-1";
  const multiple = !withdrawal && count > 1;
  selectAll.textContent = count === childInputs.length ? "ניקוי הבחירה" : "בחירת כולם";
  $("#available").hidden = count !== 1;
  if (count === 1) setMoney($("#available"), getAccount(children[0]).balance, false);
  $("#deposit-summary").hidden = !multiple || !amount;
  if (multiple && amount) {
    $("#deposit-parts").textContent = format(amount) + " ₪ לכל ילד × " + count;
    $("#deposit-total").textContent = format(amount * count) + " ₪";
  }
  $("#note-label").textContent = withdrawal ? "הערה למשיכה" : multiple ? "הערה משותפת" : "הערה להפקדה";
  $(".primary", transfer).textContent = withdrawal ? "אישור משיכה"
    : multiple ? "אישור הפקדה ל־" + count + " ילדים" : "אישור הפקדה";
}

function updateTransactionFields() {
  const withdrawal = transfer.elements.type.value === "-1";
  // Don't silently select a recipient when changing a group deposit to a withdrawal.
  const clearGroup = withdrawal && selectedChildren().length > 1;
  for (const input of childInputs) {
    if (clearGroup) input.checked = false;
    input.type = withdrawal ? "radio" : "checkbox";
  }
  selectAll.hidden = withdrawal;
  $("#recipient-label").textContent = withdrawal ? "בחירת חשבון" : "בחירת ילדים";
  $("#amount-label").textContent = withdrawal ? "סכום למשיכה בשקלים" : "סכום לכל ילד בשקלים";
  $("#note").placeholder = withdrawal ? "לדוגמה, קניית ספר" : "לדוגמה, דמי כיס";
}

function setTransferBusy(busy) {
  transfer.setAttribute("aria-busy", String(busy));
  for (const field of transfer.querySelectorAll("input, textarea, button")) field.disabled = busy;
  $("#show-settings").disabled = busy;
}

function updateNoteCount() {
  const note = $("#note");
  $("#note-count").textContent = note.value.length + "/" + note.maxLength;
}

function beginTransaction() {
  $("#parent-title").textContent = "מסך ההורים";
  login.reset();
  transfer.reset();
  login.hidden = true;
  tools.hidden = false;
  switchPanel(false);
  updateTransactionFields();
  updateNoteCount();
  renderBalances();
  refresh();
  parentDialog.scrollTop = 0;
  childInputs[0].focus({preventScroll: true});
}

login.onsubmit = async event => {
  event.preventDefault();
  const password = $("#password").value;
  const submit = $(".primary", login);
  if (submit.disabled) return;
  if (setup && password !== $("#confirm").value) {
    feedback(login, "הסיסמאות אינן תואמות.");
    return;
  }
  submit.disabled = true;
  feedback(login);
  try {
    const result = await request("login", {password, setup: setup || undefined});
    setup = null;
    if (!parentDialog.open) {
      await request("logout", {}, result.token);
      return;
    }
    session = result.token;
    expiry = setTimeout(() => {
      parentDialog.close();
      notice("מסך ההורים ננעל אוטומטית.");
    }, result.seconds * 1000);
    beginTransaction();
  } catch (error) {
    if (setup && error.status === 403) {
      setup = null;
      login.reset();
      openParent();
    }
    feedback(login, error.message);
    $("#password").select();
  } finally {
    submit.disabled = false;
  }
};

function clearSubmission() {
  feedback(transfer);
  receipt = undefined;
}

selectAll.onclick = () => {
  const checked = selectedChildren().length !== childInputs.length;
  for (const input of childInputs) input.checked = checked;
  clearSubmission();
  renderTransferSummary();
};

transfer.oninput = event => {
  clearSubmission();
  if (event.target.name === "type") updateTransactionFields();
  if (event.target.id === "note") updateNoteCount();
  else renderTransferSummary();
};

transfer.onsubmit = async event => {
  event.preventDefault();
  const submit = $(".primary", transfer);
  if (submit.disabled || !session) return;
  const children = selectedChildren();
  const withdrawal = transfer.elements.type.value === "-1";
  if (!children.length || (withdrawal && children.length !== 1)) {
    feedback(transfer, withdrawal ? "יש לבחור חשבון אחד למשיכה." : "יש לבחור לפחות ילד אחד להפקדה.");
    childInputs[0].focus();
    return;
  }
  const amount = transferAmount();
  if (!amount) {
    feedback(transfer, "יש להזין סכום חיובי עם עד שתי ספרות אחרי הנקודה.");
    return;
  }
  const change = withdrawal ? -amount : amount;
  receipt ??= crypto.randomUUID();
  const recipients = children.length === 1 ? {child: children[0]} : {children};
  const data = {...recipients, change, note: $("#note").value.trim(), receipt};
  const active = session;
  setTransferBusy(true);
  try {
    const result = await request("transactions", data, active);
    ++refreshVersion;
    accounts = result;
    if (active !== session) {
      renderBalances();
      return;
    }
    receipt = undefined;
    $("#amount").value = "";
    $("#note").value = "";
    updateNoteCount();
    if (children.length > 1) {
      for (const input of childInputs) input.checked = false;
      const names = new Intl.ListFormat("he").format(children.map(id => getAccount(id).name));
      feedback(transfer, "הופקדו " + format(amount) + " ₪ לכל אחד מהילדים שנבחרו (" + names + ").", true);
    } else {
      const verb = withdrawal ? "נמשכו מהחשבון של " : "הופקדו בחשבון של ";
      feedback(transfer, format(amount) + " ₪ " + verb + getAccount(children[0]).name + ".", true);
    }
    renderBalances();
  } catch (error) {
    if (active !== session) return;
    if (error.status === 401) {
      lock();
      openParent();
      feedback(login, error.message);
    } else {
      feedback(transfer, error.message);
      if (error.status === 409) refresh();
    }
  } finally {
    setTransferBusy(false);
  }
};

window.addEventListener("pageshow", event => { if (event.persisted) refresh(); });
window.addEventListener("pagehide", () => { if (parentDialog.open) parentDialog.close(); });
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
setInterval(() => { if (!document.hidden) refresh(); }, 30000);
renderBalances();
if (setup) openParent();
