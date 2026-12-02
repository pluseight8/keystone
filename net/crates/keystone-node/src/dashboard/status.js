'use strict';

const copy = {
  language: ['Language', 'Язык'], theme: ['Appearance', 'Оформление'],
  system: ['System', 'Системное'], light: ['Light', 'Светлое'], dark: ['Dark', 'Тёмное'],
  title: ['Keystone Network — Node Status', 'Keystone Network — состояние узла'],
  protection: ['Traffic protection', 'Защита трафика'], unread: ['Status unavailable', 'Состояние недоступно'],
  active: ['Protected path verified', 'Защищённый маршрут подтверждён'],
  blocked: ['Protected traffic blocked · reconnecting', 'Защищаемый трафик заблокирован · восстановление'],
  unknown: ['OS protection unverified', 'Защита на уровне ОС не подтверждена'],
  token: ['Local access token', 'Локальный токен доступа'], refresh: ['Refresh status', 'Обновить состояние'],
  enter: ['Enter the token issued by the local node.', 'Введите токен, выданный локальным узлом.'],
  reading: ['Reading local status…', 'Чтение состояния узла…'],
  updated: ['Local status updated.', 'Состояние узла обновлено.'],
  profile: ['Resource profile', 'Режим работы'], latency: ['Low latency', 'Низкая задержка'],
  Economy: ['Economy', 'Экономия'], Normal: ['Normal', 'Обычный'], MaxAssist: ['MaxAssist', 'Максимальная помощь'],
  saveProfile: ['Apply profile', 'Применить режим'], saveRoles: ['Apply roles', 'Применить роли'],
  assistance: ['Network assistance', 'Помощь сети'], relayRole: ['Relay encrypted traffic', 'Пересылать зашифрованный трафик'],
  exitRole: ['Operate an internet exit', 'Предоставлять интернет-выход'], diagnostics: ['Diagnostics', 'Диагностика'],
  exitPolicy: ['Set an exit policy before enabling the exit role.', 'Задайте политику выхода перед включением этой роли.'],
  usageState: ['Start with a persistent usage directory before enabling assistance.', 'Для помощи сети запустите узел с постоянным хранилищем учёта.'],
  route: ['Current route', 'Текущий маршрут'], device: ['This device', 'Это устройство'],
  relay: ['Relay', 'Ретранслятор'], destination: ['Exit', 'Выход'],
  noRoute: ['Awaiting a verified route', 'Ожидание подтверждённого маршрута'],
  network: ['Keystone network', 'Сеть Keystone'], linkUp: ['Authenticated neighbor connected', 'Связь с проверенным соседом установлена'],
  linkDown: ['No authenticated neighbor', 'Связи с проверенными соседями нет'],
  application: ['Protected application launch', 'Защищаемое приложение'],
  linux: ['System scope · Linux guard', 'Системная защита · Linux'], android: ['System scope · Android VPN', 'Системная защита · Android VPN'],
  exit: ['Selected exit', 'Выбранный выход'], noExit: ['No exit selected', 'Выход не выбран'],
  exitUp: ['verified and reachable', 'проверен и доступен'], exitDown: ['path unavailable', 'маршрут недоступен'],
  relay_changed: ['Relay changed', 'Сменился ретранслятор'],
  exit_session_reestablished: ['New session with the same exit', 'Новый сеанс с тем же выходом'],
  exit_changed: ['Selected exit changed', 'Сменился выход'],
  noSample: ['Awaiting an authenticated sample', 'Ожидается подтверждённое измерение'],
  rtt: ['Exit RTT', 'RTT до выхода'], ms: ['ms', 'мс'],
  external: ['External reachability', 'Внешняя доступность'], confirmed: ['Successful application reply observed', 'Получен ответ на запрос приложения'],
  unconfirmed: ['Not confirmed', 'Не подтверждена'], last: ['Last success', 'Последний успешный ответ'],
  metered: ['Metered connection', 'Тарифицируемое подключение'],
  relayEnabled: ['Relay permitted', 'Ретрансляция разрешена'], relayPaused: ['Relay paused', 'Ретрансляция приостановлена'],
  exitEnabled: ['Internet exit permitted', 'Роль интернет-выхода разрешена'],
  exitPaused: ['Internet exit unavailable', 'Роль интернет-выхода недоступна'],
  bytes: ['Daily KNP bytes', 'Трафик KNP за день, байт'], own: ['own', 'свои'], transit: ['transit', 'транзит'],
  overhead: ['control and overhead', 'служебный трафик'], pathChecks: ['path checks', 'проверки путей'],
};

const byId = id => document.getElementById(id);
const t = key => copy[key]?.[byId('language').value === 'ru' ? 1 : 0] || key;
const describe = parts => parts.filter(Boolean).join(' · ');
const bytes = counter => counter.rx_bytes + counter.tx_bytes;
let lastSnapshot;
let busy = false;

async function request(path, body) {
  const options = {headers: {Authorization: 'Bearer ' + byId('tok').value.trim()}};
  if (body) {
    options.method = 'POST';
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch('/api/' + path, options);
  if (!response.ok) {
    const message = {422: 'exitPolicy', 409: 'usageState'}[response.status];
    throw Error(message ? t(message) : 'HTTP ' + response.status);
  }
  return response;
}

function card(label, value, detail) {
  const group = document.createElement('section');
  group.className = 'card';
  for (const [tag, cls, text] of [['h2', '', label], ['div', 'val', value], ['p', 'detail', detail]]) {
    const row = document.createElement(tag);
    row.className = cls;
    row.textContent = text;
    group.append(row);
  }
  return group;
}

function routeCard(state, exit) {
  const count = state.path_hops;
  if (state.state !== 'Connected' || !exit.identity_verified || !Number.isInteger(count) || count < 1 || count > 16) {
    return card(t('route'), t('noRoute'), '');
  }
  const group = document.createElement('section');
  group.className = 'card route';
  const heading = document.createElement('h2');
  heading.textContent = t('route');
  const hops = document.createElement('ol');
  for (let i = 0; i <= count; i++) {
    const hop = document.createElement('li');
    hop.textContent = i === 0 ? t('device') : i === count ? t('destination') : t('relay') + ' ' + i;
    hops.append(hop);
  }
  group.append(heading, hops);
  return group;
}

function render(s) {
  const exit = s.exit_connectivity;
  const scope = s.protection_scope.kind;
  const scopeText = {
    linux_application: describe([t('application'), s.protection_scope.command]),
    linux_system: t('linux'), android_system: t('android'),
  }[scope] || t('unknown');
  const protection = scopeText === t('unknown') ? 'unknown'
    : exit.protection_blocked ? 'blocked' : exit.identity_verified ? 'active' : 'unread';
  byId('summary').textContent = t(protection);
  const rtt = s.active_exit_rtt;
  const date = exit.external.last_success_unix_ms;
  const account = s.accounting;
  const checks = bytes(account.daily_path_maintenance);
  const number = value => value.toLocaleString(byId('language').value);
  byId('out').replaceChildren(
    card(t('network'), t(exit.network_reachable ? 'linkUp' : 'linkDown'), scopeText),
    card(t('exit'), exit.selected_exit ? describe([exit.selected_exit.slice(0, 12), t(exit.identity_verified ? 'exitUp' : 'exitDown')]) : t('noExit'),
      describe([exit.last_change && t(exit.last_change.kind), rtt ? `${t('rtt')} p50 ${number(rtt.p50_ms)} ${t('ms')} · p95 ${number(rtt.p95_ms)} ${t('ms')}` : t('noSample')])),
    routeCard(s.connection_state, exit),
    card(t('external'), t(exit.external.state === 'observed' ? 'confirmed' : 'unconfirmed'),
      date == null ? '' : `${t('last')} ${new Date(date).toLocaleString(byId('language').value)}`),
    card(t('profile'), t(s.active_profile), describe([s.underlay.link_type, s.underlay.metered && t('metered')])),
    card(t('assistance'), t(s.assist_allowed ? 'relayEnabled' : 'relayPaused'), t(s.exit_allowed ? 'exitEnabled' : 'exitPaused')),
    card(t('bytes'), `${number(bytes(account.daily_own_app))} ${t('own')} · ${number(bytes(account.daily_transit))} ${t('transit')}`,
      `${number(bytes(account.daily_overhead) - checks)} ${t('overhead')} · ${number(checks)} ${t('pathChecks')}`),
  );
}

function status(message, translated = true) {
  byId('status').dataset.message = translated ? message : '';
  byId('status').textContent = translated ? t(message) : message;
}

async function refresh(path, body) {
  if (busy) return;
  busy = true;
  const buttons = ['refresh', 'save-profile', 'save-roles'].map(byId);
  buttons.forEach(button => { button.disabled = true; });
  status('reading');
  let actionError = '';
  try {
    if (path) {
      try { await request(path, body); }
      catch (error) { actionError = error.message; }
    }
    const s = await (await request('status')).json();
    lastSnapshot = s;
    render(s);
    byId('profile').value = s.preferred_profile;
    byId('latency').checked = s.low_latency_mode;
    byId('relay').checked = s.roles.relay;
    byId('exit').checked = s.roles.exit;
    byId('settings').hidden = false;
    byId('hist').textContent = actionError || JSON.stringify({external: s.exit_connectivity.external, assistance: s.assist_pause_reason, service: s.accounting.daily_service, conflicts: s.setting_conflicts, history: s.route_history}, null, 2);
    status(actionError || 'updated', !actionError);
  } catch (error) {
    lastSnapshot = undefined;
    byId('summary').textContent = t('unread');
    byId('out').replaceChildren();
    byId('settings').hidden = true;
    byId('hist').textContent = error.message;
    status(error.message, false);
  } finally {
    buttons.forEach(button => { button.disabled = false; });
    busy = false;
  }
}

function applyLanguage() {
  document.documentElement.lang = byId('language').value;
  document.title = t('title');
  document.querySelectorAll('[data-copy]').forEach(element => { element.textContent = t(element.dataset.copy); });
  if (lastSnapshot) render(lastSnapshot);
  else byId('summary').textContent = t('unread');
  const message = byId('status').dataset.message;
  if (message) status(message);
}

byId('language').value = navigator.language.startsWith('ru') ? 'ru' : 'en';
byId('language').addEventListener('change', applyLanguage);
byId('theme').addEventListener('change', () => { document.documentElement.dataset.theme = byId('theme').value; });
byId('credentials').addEventListener('submit', event => { event.preventDefault(); refresh(); });
byId('save-profile').addEventListener('click', () => refresh('profile', {preferred_profile: byId('profile').value, low_latency_mode: byId('latency').checked}));
byId('save-roles').addEventListener('click', () => refresh('roles', {relay: byId('relay').checked, exit: byId('exit').checked}));
status('enter');
applyLanguage();
