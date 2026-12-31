// Suorita projektin hakemistossa komennolla node --test
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");

const html = readFileSync(join(__dirname, "..", "Ostoslista.html"), "utf8");
const mod = {exports:{}};
new Function("module", html.split("<script>")[1].split("</script>")[0])(mod);
const {normalize, inShoppingOrder, addProduct, shareText, summary, Hinnat} = mod.exports;

const rowsFor = names => normalize(names.map((name, i) => ({
  id: String(i), name, qty: i + 1, cents: i * 10, bought: i === 1
})));
const namesOf = rows => rows.map(row => row.name);

test("Saman osaston tuotteet pysyvät peräkkäin myös suodatettaessa", () => {
  const rows = rowsFor(["Muistilappu", "Maitoa", "Pekoni", "Banaanit", "Juusto", "Jauheliha", "Omena", "Jäätelö"]);
  const before = JSON.stringify(rows);
  const ordered = inShoppingOrder(rows);
  assert.deepEqual(namesOf(ordered), ["Banaanit", "Omena", "Pekoni", "Jauheliha", "Maitoa", "Juusto", "Jäätelö", "Muistilappu"]);
  assert.deepEqual(inShoppingOrder(rows.filter(r => !r.bought)), ordered.filter(r => !r.bought));
  assert.deepEqual(summary(ordered), summary(rows));
  assert.equal(JSON.stringify(rows), before);
  assert.deepEqual(inShoppingOrder([]), []);
});

test("Jaettava viesti seuraa listan järjestystä ilman väliotsikoita", () => {
  const rows = rowsFor(["JUUSTO", "tomaatti", "kana", "Valio kevytmaito 1 l"]);
  const lines = shareText(rows).split("\n");
  assert.deepEqual(lines.slice(0, 7), [
    "Ostoslista", "", "- tomaatti (2 kpl, ostettu)", "- kana (3 kpl)", "- JUUSTO", "- Valio kevytmaito 1 l (4 kpl)", ""
  ]);
});

test("Hinnaston tuotteet ja niiden rinnakkaisnimet tulevat ennen tuntemattomia", () => {
  for (const p of Hinnat.products) {
    const rows = rowsFor(["Erikoistoive", p.name, p.id, p.title, ...p.aliases]);
    assert.equal(inShoppingOrder(rows).at(-1), rows[0], p.name);
  }
});

const add = (rows, name, qty = 1, cents = null) => addProduct(rows, {name, qty, cents}).next;

test("Kolme maitoa ja myöhemmin yksi lisää kasvattavat saman rivin määrän neljään", () => {
  for (const start of [add([], "Maito", 3), add(add(add([], "Maito"), "maito"), "MAITO")]) {
    const rows = add(add(start, "Tomaatti"), "Juusto");
    const result = add(rows, "maito");
    assert.deepEqual(result, [{...rows[0], qty:4}, rows[1], rows[2]]);
    assert.equal(rows[0].qty, 3);
    assert.deepEqual(namesOf(inShoppingOrder(result)), ["Tomaatti", "Maito", "Juusto"]);
    assert.equal(shareText(result), "Ostoslista\n\n- Tomaatti\n- Maito (4 kpl)\n- Juusto");
  }
});

test("Sama nimi yhdistyy kirjainkoosta ja välilyönneistä riippumatta, eri laatu ja koko säilyvät", () => {
  let rows = add([], "Kevytmaito 1 l");
  rows = add(rows, "KEVYTMAITO   1 l", 2);
  rows = add(rows, "Kevytmaito 2 l");
  rows = add(rows, "Täysmaito 1 l");
  assert.deepEqual(rows.map(r => r.qty), [3, 1, 1]);
});

test("Aiemmin ostetut ja eri yksikköhinnat pysyvät erillään", () => {
  const purchased = {...add([], "Maito", 2, 150)[0], bought:true};
  let rows = add([purchased], "Maito", 1, 150);
  rows = add(rows, "Maito", 2);
  rows = add(rows, "Maito", 1, 120);
  rows = add(rows, "Maito", 1, 120);
  assert.deepEqual(rows.map(r => [r.qty, r.cents, r.bought]), [[2,150,true], [3,150,false], [2,120,false]]);
  assert.deepEqual(summary(rows), {total:990, paid:300, left:690, bought:1, unpriced:0});
});

test("Vanhan listan samanhintaiset rivit yhdistyvät uutta tuotetta lisättäessä", () => {
  const old = normalize(["Maito", "Kurkku", "maito", "MAITO"].map((name, i) => ({id:String(i), name, bought:false})));
  assert.deepEqual(add(old, "Maito"), [{...old[0], qty:4}, old[1]]);
  assert.equal(old.length, 4);
});

test("Yhteismäärä ei ylitä rivin rajaa", () => {
  const rows = add([], "Maito", 9999);
  assert.ok(addProduct(rows, {name:"Maito", qty:1, cents:null}).error);
  assert.equal(rows[0].qty, 9999);
});

test("Leikkelehaku näyttää koko valikoiman ilman sattumanvaraista hintaa", () => {
  const names = ["broilerileike", "kalkkunaleike", "keittokinkku", "lauantaimakkara",
    "maksamakkara", "meetvursti", "naudanpaistileike", "palvikinkku", "salami",
    "saunapalvi", "ylikypsä kinkku"];
  for (const q of ["leikkele", "Leikkeleet", "leikkeleitä", "leike", "leikkeet"]) {
    const results = namesOf(Hinnat.search(q));
    for (const name of names) assert.ok(results.includes(name), q + " / " + name);
    assert.equal(Hinnat.lookup(q), undefined);
  }
  assert.equal(Hinnat.lookup("Metukka").name, "meetvursti");
  assert.equal(Hinnat.lookup("kanaleike").name, "broilerileike");
  assert.equal(Hinnat.lookup("kana").name, "kana");
  assert.equal(Hinnat.lookup("makkara").name, "makkara");
  const rows = rowsFor(["Pekoni", "Maito", ...names, "Jauheliha"]);
  assert.deepEqual(namesOf(inShoppingOrder(rows)), ["Pekoni", ...names, "Jauheliha", "Maito"]);
});

test("Leikkeleiden hinnat, hakusanat ja pakkauskoot vastaavat julkaistavaa hinnastoa", () => {
  const catalog = JSON.parse(readFileSync(join(__dirname, "..", "hinnat.json"), "utf8"));
  const cuts = catalog.filter(p => p.category === "leikkeleet");
  assert.deepEqual(Hinnat.products.filter(p => p.category === "leikkeleet"), cuts);
  for (const p of cuts) {
    for (const key of [p.id, p.name, p.title, ...p.aliases, p.name + " " + p.unit]) {
      assert.equal(Hinnat.lookup(key)?.id, p.id, key);
    }
    assert.ok(Hinnat.quote(p).cents > 0);
    for (const o of p.offers) {
      assert.equal(o.ean, p.id);
      assert.ok(o.url.endsWith(p.id));
      assert.equal(Hinnat.quote(p, o.shop).cents, o.cents);
    }
  }
});

test("Isot pakkaukset löytyvät omilla hinnoillaan ja entiset koot säilyvät", () => {
  for (const [base, small, large, labels] of [
    ["naudan jauheliha", "400 g", "700 g", ["naudan jauheliha 700g", "jauheliha 0,7 kg"]],
    ["kanasuikaleet", "250 g", "700 g", ["iso kanapaketti", "kanasuikale 700g", "kana 700 g"]],
    ["rahka", "250 g", "500 g", ["rahka 500g", "500 g maitorahka", "rahka 0,5 kg"]]
  ]) {
    const original = Hinnat.lookup(base);
    const big = Hinnat.lookup(base + " " + large);
    assert.equal(original.unit, small);
    assert.equal(big.unit, large);
    assert.notEqual(big.id, original.id);
    for (const label of labels) {
      assert.equal(Hinnat.search(label)[0], big, label);
      assert.equal(Hinnat.estimate({name:label}).auto.p, big, label);
    }
  }
});

test("Puuttuvaa pakkauskokoa voi hakea ilman väärää hinta-arviota", () => {
  for (const name of ["kanasuikale 600g", "kanasuikaleet 600 g", "kana 600 g"]) {
    assert.equal(Hinnat.search(name)[0].name, "kanasuikaleet 700 g");
    assert.equal(Hinnat.lookup(name), undefined);
    assert.equal(Hinnat.estimate({name, cents:null}).cents, null);
  }
  assert.equal(Hinnat.lookup("kana").unit, "250 g");
  assert.equal(Hinnat.lookup("kinkkusuikaleet").name, "kinkkusuikale");
  assert.equal(Hinnat.lookup("feta").name, "fetajuusto");
  assert.equal(Hinnat.lookup("Aura-juusto").name, "aurajuusto");
});

test("Ostoslistan tuotteet löytyvät molemmista hinnastoista ja oikeilta osastoilta", () => {
  const catalog = JSON.parse(readFileSync(join(__dirname, "..", "hinnat.json"), "utf8"));
  assert.deepEqual(Hinnat.products, catalog);
  assert.equal(new Set(catalog.map(p => p.id)).size, catalog.length);
  const names = ["naudan jauheliha 700g", "kanasuikaleet 700 g", "fetajuusto", "aurajuusto",
    "juustoraaste", "basilika", "kirsikkatomaatti", "täysmaito", "rahka 500g", "mehukeitto",
    "ananaspurkki", "kinkkusuikale"];
  for (const name of names) {
    const p = Hinnat.lookup(name);
    assert.ok(Hinnat.quote(p)?.cents > 0, name);
    for (const key of [p.id, p.name, p.title, ...p.aliases]) {
      assert.equal(Hinnat.lookup(key), p, key);
    }
    for (const o of p.offers) {
      assert.equal(o.ean, p.id);
      assert.ok(o.url.endsWith(p.id));
      assert.equal(Hinnat.quote(p, o.shop).cents, o.cents);
    }
  }
  assert.deepEqual(namesOf(inShoppingOrder(rowsFor(names))), [
    "basilika", "kirsikkatomaatti", "naudan jauheliha 700g", "kanasuikaleet 700 g", "kinkkusuikale",
    "fetajuusto", "aurajuusto", "juustoraaste", "täysmaito", "rahka 500g", "mehukeitto", "ananaspurkki"
  ]);
});
