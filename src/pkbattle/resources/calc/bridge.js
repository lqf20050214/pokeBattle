/* pokeBattle ← @smogon/calc 桥接层（在 V8 沙箱里运行）
 *
 * 用法（Python 侧）：ctx.call("pkbCalc", payload_json) -> JSON 字符串
 *   payload = [ {"a": {...}, "d": {...}, "move": "Hyper Voice", "field": {...}}, ... ]
 *   返回     = [ {"low":75,"high":88,"damage":[...16],"hp":184,"speciesA":"...","speciesD":"..."},
 *                {"error":"..."} ]
 *
 * 本文件必须在 data.min.js / production.min.js 之后加载。
 */
var window = globalThis;
window.window = window;
if (typeof require !== 'function') {
  window.require = function () { return {}; };
  var require = window.require;
}

var PKB_GEN = null;

function pkbGen() {
  if (!PKB_GEN) PKB_GEN = window.calc.Generations.get(9);
  return PKB_GEN;
}

function pkbSpeciesTable() {
  var gen = pkbGen();
  return (gen && gen.species) || null;
}

function pkbSpeciesExists(name) {
  try {
    var table = pkbSpeciesTable();
    if (!table || !table.get || !name) return false;
    return !!table.get(window.calc.toID(name));
  } catch (e) {
    return false;
  }
}

function pkbPickSpecies(names) {
  if (typeof names === 'string') return pkbSpeciesExists(names) ? names : null;
  for (var i = 0; names && i < names.length; i++) {
    if (pkbSpeciesExists(names[i])) return names[i];
  }
  return null;
}

function pkbEvs(evs) {
  evs = evs || {};
  return {
    hp: evs.hp || 0, atk: evs.atk || 0, def: evs.def || 0,
    spa: evs.spa || 0, spd: evs.spd || 0, spe: evs.spe || 0
  };
}

function pkbMake(spec, species, calc, gen) {
  var opts = {
    level: 50,
    ivs: { hp: 31, atk: 31, def: 31, spa: 31, spd: 31, spe: 31 },
    evs: pkbEvs(spec.evs),
    nature: spec.nature || 'Hardy',
    ignoreItemErrors: true
  };
  if (spec.ability) opts.ability = spec.ability;
  if (spec.item) opts.item = spec.item;
  if (spec.boosts) opts.boosts = spec.boosts;
  return new calc.Pokemon(gen, species, opts);
}

function pkbField(calc, gen, f) {
  f = f || {};
  var field = new calc.Field(gen);
  field.isDoubles = f.doubles !== false;
  field.gameType = field.isDoubles ? 'Doubles' : 'Singles';
  if (f.weather) field.weather = f.weather;
  if (f.terrain) field.terrain = f.terrain;
  field.isFairyAura = !!f.fairy_aura;
  field.isDarkAura = !!f.dark_aura;
  field.isAuraBreak = !!f.aura_break;
  field.isSwordOfRuin = !!f.sword_of_ruin;
  field.isBeadsOfRuin = !!f.beads_of_ruin;
  field.isTabletsOfRuin = !!f.tablets_of_ruin;
  field.isVesselOfRuin = !!f.vessel_of_ruin;

  var ds = f.defender_side || {};
  field.defenderSide.isReflect = !!ds.reflect;
  field.defenderSide.isLightScreen = !!ds.light_screen;
  field.defenderSide.isAuroraVeil = !!ds.aurora_veil;
  field.defenderSide.isFriendGuard = !!ds.friend_guard;

  var as = f.attacker_side || {};
  field.attackerSide.isHelpingHand = !!as.helping_hand;
  field.attackerSide.isBattery = !!as.battery;
  field.attackerSide.isPowerSpot = !!as.power_spot;
  return field;
}

function pkbCalcOne(r) {
  try {
    var calc = window.calc;
    var gen = pkbGen();
    var speciesA = pkbPickSpecies(r.a.species);
    if (!speciesA) return { error: 'species-a: ' + JSON.stringify(r.a.species) };
    var speciesD = pkbPickSpecies(r.d.species);
    if (!speciesD) return { error: 'species-d: ' + JSON.stringify(r.d.species) };

    var field = pkbField(calc, gen, r.field);
    var atk = pkbMake(r.a, speciesA, calc, gen);
    var def = pkbMake(r.d, speciesD, calc, gen);
    var calcMove = new calc.Move(gen, r.move);
    if (!calcMove.bp && r.power) {
      // 引擎数据里没有这招（版本差异/Champions 专属）→ 让 Python 侧回退
      return { error: 'unknown move: ' + r.move };
    }
    var res = calc.calculate(gen, atk, def, calcMove, field);

    var dmg = res.damage;
    if (typeof dmg === 'number') dmg = [dmg];        // 免疫时引擎直接给 0
    if (Array.isArray(dmg) && Array.isArray(dmg[0])) {
      return { error: 'multi-hit move not supported' };
    }
    if (!Array.isArray(dmg) || !dmg.length) {
      return { error: 'no damage value' };
    }
    return {
      speciesA: speciesA,
      speciesD: speciesD,
      low: Math.min.apply(null, dmg),
      high: Math.max.apply(null, dmg),
      damage: dmg,
      hp: def.stats.hp,
      desc: res.desc ? res.desc() : ''
    };
  } catch (e) {
    var msg = String((e && e.message) || e);
    // 这版引擎在「完全免疫」时会抛 damage[damage.length - 1] === 0，等价于 0 伤害
    if (msg.indexOf('=== 0') >= 0) {
      return {
        speciesA: typeof speciesA === 'string' ? speciesA : '',
        speciesD: typeof speciesD === 'string' ? speciesD : '',
        low: 0, high: 0, damage: [0], hp: 0, desc: 'immune'
      };
    }
    return { error: msg };
  }
}

window.pkbCalc = function (payload) {
  var reqs = JSON.parse(payload);
  var out = [];
  for (var i = 0; i < reqs.length; i++) {
    out.push(pkbCalcOne(reqs[i]));
  }
  return JSON.stringify(out);
};

window.pkbSelfTest = function () {
  var info = { ok: false };
  try {
    info.calcKeys = Object.keys(window.calc).join(',');
    info.hasSpeciesTable = !!pkbSpeciesTable();
    info.salamence = pkbSpeciesExists('salamence');
    info.megaY = pkbSpeciesExists('charizard-mega-y');
    info.ok = !!(window.calc && info.hasSpeciesTable && info.salamence);
  } catch (e) {
    info.error = String((e && e.message) || e);
  }
  return JSON.stringify(info);
};
