/*
 * DataNaut savings model – the browser copy of landing/roi.py.
 *
 * Same assumptions and the same arithmetic as roi.estimate(); the test
 * landing.tests.RoiModelParityTests runs both on the same inputs and fails
 * if they ever disagree. Change both files together.
 *
 * Works in the browser (window.DataNautROI) and in Node (module.exports).
 */
(function (root, factory) {
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.DataNautROI = api;
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  // key, unused share, can be bought twice
  var CATEGORIES = [
    ['software', 0.15, true],
    ['data', 0.12, true],
    ['mobile', 0.08, false],
    ['subscriptions', 0.10, true]
  ];
  var DUPLICATE_RATE = 0.04;   // of spend where the same product is often bought twice
  var OVERBILLING_RATE = 0.02; // of all spend: invoices above the contracted price
  var METHOD_FACTOR = { none: 1.3, spreadsheet: 1.0, tool: 0.6 };
  var SCENARIOS = [['conservative', 0.5], ['target', 0.7], ['optimistic', 0.9]];
  var MAX_SPEND = 100000000;
  var MAX_EMPLOYEES = 200000;
  var NUMBER = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;

  // Python's round(): halves go to the even neighbour.
  function pyRound(x) {
    var r = Math.round(x);
    if (Math.abs(x % 1) === 0.5 && r % 2 !== 0) r -= 1;
    return r;
  }

  // Same as roi._num: strip "," and " ", clamp to [0, top], fall back to default.
  function num(value, top) {
    if (value === null || value === undefined || typeof value === 'boolean') return 0;
    var s = String(value).replace(/[, ]/g, '');
    var n;
    if (NUMBER.test(s)) n = Number(s);
    else if (/^[+-]?(inf|infinity)$/i.test(s)) n = s.charAt(0) === '-' ? -Infinity : Infinity;
    else if (/^[+-]?nan$/i.test(s)) n = 0;
    else return 0;
    n = Math.max(0, n);
    return top !== undefined ? Math.min(n, top) : n;
  }

  function estimate(data, defaultCompany) {
    data = data || {};
    var method = Object.prototype.hasOwnProperty.call(METHOD_FACTOR, data.method) ? data.method : 'spreadsheet';
    var factor = METHOD_FACTOR[method];
    var spend = {}, unused = {}, total = 0, dupBase = 0, unusedSum = 0;
    CATEGORIES.forEach(function (c) {
      var k = c[0];
      spend[k] = pyRound(num(data['spend_' + k], MAX_SPEND));
    });
    CATEGORIES.forEach(function (c) {
      var k = c[0];
      unused[k] = spend[k] * c[1] * factor;
      unusedSum += unused[k];
      if (c[2]) dupBase += spend[k];
      total += spend[k];
    });
    var duplicates = dupBase * DUPLICATE_RATE * factor;
    var overbilling = total * OVERBILLING_RATE * factor;
    var exposure = unusedSum + duplicates + overbilling;
    var scenarios = {};
    SCENARIOS.forEach(function (s) { scenarios[s[0]] = exposure * s[1]; });
    var employees = Math.trunc(num(data.employees, MAX_EMPLOYEES));
    var company = String(data.company || '').trim().slice(0, 120) || defaultCompany || 'Your company';
    return {
      company: company,
      employees: employees,
      method: method,
      spend: spend,
      unused: unused,
      duplicates: duplicates,
      overbilling: overbilling,
      total_spend: total,
      exposure: exposure,
      scenarios: scenarios,
      target: scenarios.target,
      share: total ? exposure / total : 0,
      per_employee: employees ? scenarios.target / employees : 0
    };
  }

  return {
    CATEGORIES: CATEGORIES,
    DUPLICATE_RATE: DUPLICATE_RATE,
    OVERBILLING_RATE: OVERBILLING_RATE,
    METHOD_FACTOR: METHOD_FACTOR,
    SCENARIOS: SCENARIOS,
    MAX_SPEND: MAX_SPEND,
    MAX_EMPLOYEES: MAX_EMPLOYEES,
    estimate: estimate,
    pyRound: pyRound
  };
});
