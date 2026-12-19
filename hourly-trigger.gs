// Runs in the bot's Google account. It does two jobs:
//   1. starts the apartment bot on GitHub every hour from 7am to 9pm Pacific
//   2. stores the dashboard's "Contacted" marks, so both of you see the same ones
// The GitHub token goes in Project Settings > Script properties, never here.

function startBot() {
  const hour = Number(Utilities.formatDate(new Date(), 'America/Los_Angeles', 'H'));
  if (hour < 7 || hour > 21) return;
  runWorkflow();
}

function runWorkflow() {
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) throw new Error('Add GITHUB_TOKEN in Project Settings > Script properties.');
  const url = 'https://api.github.com/repos/TGupta05/sf-apartment-bot/actions/workflows/find-apartments.yml/dispatches';
  const res = UrlFetchApp.fetch(url, {
    method: 'post',
    contentType: 'application/json',
    headers: { Authorization: 'Bearer ' + token.trim(), Accept: 'application/vnd.github+json' },
    payload: JSON.stringify({ ref: 'main' }),
    muteHttpExceptions: true,
  });
  const code = res.getResponseCode();
  if (code < 200 || code > 299) throw new Error('GitHub said ' + code + ': ' + res.getContentText());
  console.log('Started the bot.');
}

// Run this once. It starts the bot now and turns on the hourly timer.
function setup() {
  runWorkflow();
  ScriptApp.getProjectTriggers().forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('startBot').timeBased().everyHours(1).create();
  console.log('Hourly timer is on.');
}

// ---- shared "Contacted" marks ----
// Anyone who has the web app address can see and change the marks, and nothing
// else. Keep the address out of the public repo.

const MARK = 'contacted:';

function marks() {
  const all = PropertiesService.getScriptProperties().getProperties();
  const out = {};
  for (const k in all) {
    if (k.startsWith(MARK)) out[k.slice(MARK.length)] = Number(all[k]);
  }
  return out;
}

function reply() {
  return ContentService.createTextOutput(JSON.stringify({ contacted: marks() }))
    .setMimeType(ContentService.MimeType.JSON);
}

function doGet() {
  return reply();
}

// Body: {"changes": {"<listing id>": true or false}}
function doPost(e) {
  const props = PropertiesService.getScriptProperties();
  const changes = JSON.parse(e.postData.contents).changes || {};
  const now = marks();
  let count = Object.keys(now).length;
  for (const id of Object.keys(changes).slice(0, 200)) {
    if (id.length > 200) continue;
    if (!changes[id]) props.deleteProperty(MARK + id);
    else if (!now[id] && count++ < 1000) props.setProperty(MARK + id, String(Date.now()));
  }
  return reply();
}
