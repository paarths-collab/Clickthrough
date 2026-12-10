'use strict';
const fs = require('node:fs');
const path = require('node:path');
const { TallyError } = require('./format');

const ENV = { ledger: 'TALLY_LEDGER', currency: 'TALLY_CURRENCY', locale: 'TALLY_LOCALE', date_format: 'TALLY_DATE_FORMAT' };
const OPTION = { ledger: 'ledger', currency: 'currency', locale: 'locale', date_format: 'date-format' };
const DEFAULTS = { ledger: './tally.db', currency: 'USD', locale: 'en-US', date_format: 'mdy' };
const KEYS = Object.keys(DEFAULTS);
const LOCALES = ['en-US', 'de-DE'];
const DATE_FORMATS = ['mdy', 'dmy'];

function pick(key, flags, env, file) {
  if (env[ENV[key]]) return { value: env[ENV[key]], source: 'env' };
  if (flags[OPTION[key]] !== undefined) return { value: flags[OPTION[key]], source: 'flag' };
  if (file[key] !== undefined) return { value: file[key], source: 'file' };
  return { value: DEFAULTS[key], source: 'default' };
}

// Returns the value as it is used, or null when it is not allowed.
function check(key, value) {
  if (typeof value !== 'string' || value === '') return null;
  if (key === 'currency') return /^[A-Za-z]{3}$/.test(value) ? value.toUpperCase() : null;
  if (key === 'locale') return LOCALES.includes(value) ? value : null;
  if (key === 'date_format') return DATE_FORMATS.includes(value) ? value : null;
  return value;
}

function findConfigFile(flags, env, cwd) {
  const named = flags.config !== undefined ? flags.config : env.TALLY_CONFIG || null;
  if (named !== null) {
    const full = path.resolve(cwd, named);
    if (!fs.existsSync(full)) throw new TallyError(1, `config file not found: ${named}`);
    return full;
  }
  const local = path.join(cwd, 'tally.config.json');
  return fs.existsSync(local) ? local : null;
}

function readConfigFile(file) {
  if (!file) return {};
  let data;
  try {
    data = JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch (error) {
    if (error instanceof SyntaxError) throw new TallyError(3, `${file} is not valid JSON`);
    throw new TallyError(1, `cannot read ${file}: ${error.message}`);
  }
  if (!data || typeof data !== 'object' || Array.isArray(data)) throw new TallyError(3, `${file} is not valid JSON`);
  for (const key of KEYS) {
    if (data[key] !== undefined && check(key, data[key]) === null) {
      throw new TallyError(3, `${file}: bad ${key} "${data[key]}"`);
    }
  }
  const rules = data.rules === undefined ? [] : data.rules;
  const valid = Array.isArray(rules) && rules.every((rule) => rule && typeof rule === 'object'
    && typeof rule.match === 'string' && typeof rule.category === 'string');
  if (!valid) throw new TallyError(3, `${file}: rules must be a list of {match, category}`);
  return { ...data, rules: rules.map((rule) => ({ match: rule.match, category: rule.category })) };
}

function resolveSettings(flags, env, cwd) {
  const configFile = findConfigFile(flags, env, cwd);
  const file = readConfigFile(configFile);
  const settings = {};
  for (const key of KEYS) {
    const chosen = pick(key, flags, env, file);
    const value = check(key, chosen.value);
    if (value === null) throw new TallyError(2, `bad ${key} "${chosen.value}"`);
    settings[key] = { value, source: chosen.source };
  }
  return { settings, rules: file.rules || [], configFile };
}

function ledgerPath(ctx) {
  return path.resolve(ctx.cwd, ctx.settings.ledger.value);
}

module.exports = { resolveSettings, ledgerPath, KEYS };
