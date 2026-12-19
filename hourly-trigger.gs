// Starts the apartment bot on GitHub every hour from 7am to 9pm Pacific.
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
