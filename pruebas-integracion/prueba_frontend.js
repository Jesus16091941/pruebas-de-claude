// Ejecuta public/vecired.js en un entorno mínimo (sin navegador) para comprobar:
//  1) qué backend elige según el dominio (cambio 6), y
//  2) el registro de profesional: token guardado, Authorization en la subida,
//     y sesión conservada si la subida falla (cambio 4).
'use strict';
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const REPO = '/home/claude/vecired2.0/public/';
const codigo = fs.readFileSync(REPO + 'vecired.js', 'utf8');

function almacen() {
  const m = new Map();
  return {
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => m.set(k, String(v)),
    removeItem: (k) => m.delete(k),
    _m: m,
  };
}

function cargar(hostname, respuestas) {
  const llamadas = [];
  const toasts = [];
  const sessionStorage = almacen();
  const localStorage = almacen();
  localStorage.setItem('vecired:seed-version', '99'); // no sembrar cuentas demo
  const document = {
    readyState: 'loading',
    addEventListener: () => {},
    querySelectorAll: () => [],
    querySelector: () => null,
    createElement: () => ({ setAttribute() {}, appendChild() {}, classList: { add() {} }, remove() {} }),
    body: { appendChild() {} },
    documentElement: { classList: { add() {}, remove() {} }, clientWidth: 1000 },
  };
  const win = {
    location: { hostname, pathname: '/INT-02.html', search: '', href: '' },
    document, sessionStorage, localStorage,
    addEventListener: () => {},
    crypto: undefined,
    navigator: { userAgent: 'node', geolocation: undefined },
    matchMedia: () => ({ matches: false }),
    setTimeout: (fn) => fn(),
    console,
    fetch: (url, opciones) => {
      llamadas.push({ url, opciones });
      const r = respuestas.shift();
      if (!r) return Promise.reject(new Error('sin respuesta simulada'));
      return Promise.resolve({ ok: r.status < 400, status: r.status, json: () => Promise.resolve(r.cuerpo) });
    },
  };
  win.window = win;
  vm.createContext(win);
  vm.runInContext(codigo, win);
  // Captura los avisos sin tocar el DOM.
  return { win, llamadas, toasts, sessionStorage };
}

// FormData mínimo con la interfaz que usa vecired.js
class FormDataFalso {
  constructor() { this.e = []; }
  append(k, v) { this.e.push([k, v]); }
  has(k) { return this.e.some(([n]) => n === k); }
}

function formularioProfesional(conArchivos) {
  const valores = {
    correo: 'pro@prueba.cl', password: 'clave-larga-1', nombre: 'Pro Prueba', telefono: '9 1111 2222',
    direccion: 'Calle 1', barrio: 'Centro', especialidad: 'Gasfitería', rut: '11.111.111-1',
  };
  const elementos = {};
  for (const [k, v] of Object.entries(valores)) elementos[k] = { value: v };
  elementos.comprobante = { files: conArchivos ? [{ name: 'c.pdf' }] : [] };
  elementos.fotos_trabajos = { files: conArchivos ? [{ name: 'f1.png' }, { name: 'f2.png' }] : [] };
  return {
    elements: { namedItem: (n) => elementos[n] || null, [Symbol.iterator]: function* () {} },
    getAttribute: (a) => (a === 'data-vr-perfil' ? 'certificado' : null),
  };
}

async function main() {
  // --- 1) Backend según dominio -------------------------------------------
  const casos = [
    ['veci-red2-0.vercel.app', 'https://vecired20-production.up.railway.app'],
    ['veci-red2-0-git-fix-archivos-autenticacion-pro-int.vercel.app', 'https://vecired20-staging-int08.up.railway.app'],
    ['veci-red2-0-abc123-pro-int.vercel.app', 'https://vecired20-staging-int08.up.railway.app'],
    ['veci-red2-0-pro-int.vercel.app', 'https://vecired20-staging-int08.up.railway.app'],
    ['localhost', 'https://vecired20-staging-int08.up.railway.app'],
  ];
  for (const [host, esperado] of casos) {
    const { win } = cargar(host, []);
    assert.strictEqual(win.VeciRed.API_BASE, esperado, host);
  }
  console.log('OK  backend según dominio (' + casos.length + ' dominios)');

  // --- 2) Registro de profesional con archivos ----------------------------
  {
    const env = cargar('veci-red2-0-abc123-pro-int.vercel.app', [
      { status: 201, cuerpo: { token: 'TOKEN-REGISTRO-XYZ', id_usuario: 42, nombre: 'Pro Prueba' } },
      { status: 200, cuerpo: { cantidad: 3 } },
    ]);
    env.win.FormData = FormDataFalso;
    vm.runInContext('FormData = window.FormData', env.win);
    const usuario = await env.win.VeciRed.users.registerFromForm(formularioProfesional(true));
    assert.ok(usuario && usuario.id === '42', 'usuario devuelto');
    assert.strictEqual(env.llamadas.length, 2);
    assert.strictEqual(env.llamadas[0].url, 'https://vecired20-staging-int08.up.railway.app/registro/profesional');
    assert.strictEqual(env.llamadas[1].url, 'https://vecired20-staging-int08.up.railway.app/profesionales/42/archivos');
    assert.strictEqual(env.llamadas[1].opciones.headers.Authorization, 'Bearer TOKEN-REGISTRO-XYZ');
    assert.ok(!('Content-Type' in env.llamadas[1].opciones.headers), 'sin Content-Type manual');
    assert.strictEqual(JSON.parse(env.sessionStorage.getItem('vecired:token')), 'TOKEN-REGISTRO-XYZ');
    assert.ok(env.sessionStorage.getItem('vecired:user'), 'sesión guardada');
    assert.ok(!JSON.parse(env.sessionStorage.getItem('vecired:user')).token, 'el token no va dentro del usuario');
    console.log('OK  registro con archivos: token guardado y enviado como Authorization');
  }

  // --- 3) Registro sin archivos: no hay segunda llamada --------------------
  {
    const env = cargar('veci-red2-0-abc123-pro-int.vercel.app', [
      { status: 201, cuerpo: { token: 'T2', id_usuario: 43, nombre: 'Pro Prueba' } },
    ]);
    env.win.FormData = FormDataFalso;
    vm.runInContext('FormData = window.FormData', env.win);
    const usuario = await env.win.VeciRed.users.registerFromForm(formularioProfesional(false));
    assert.ok(usuario && usuario.id === '43');
    assert.strictEqual(env.llamadas.length, 1);
    assert.strictEqual(JSON.parse(env.sessionStorage.getItem('vecired:token')), 'T2');
    console.log('OK  registro sin archivos: una sola llamada, sesión con token');
  }

  // --- 4) La subida falla (p. ej. 403/400): la cuenta conserva la sesión ---
  {
    const env = cargar('veci-red2-0-abc123-pro-int.vercel.app', [
      { status: 201, cuerpo: { token: 'T3', id_usuario: 44, nombre: 'Pro Prueba' } },
      { status: 400, cuerpo: { detail: 'Cada archivo debe pesar como máximo 5 MB' } },
    ]);
    env.win.FormData = FormDataFalso;
    vm.runInContext('FormData = window.FormData', env.win);
    const usuario = await env.win.VeciRed.users.registerFromForm(formularioProfesional(true));
    assert.ok(usuario && usuario.id === '44', 'la cuenta creada conserva la sesión');
    assert.ok(env.sessionStorage.getItem('vecired:user'));
    assert.strictEqual(JSON.parse(env.sessionStorage.getItem('vecired:token')), 'T3');
    console.log('OK  fallo en archivos: sesión conservada (antes se perdía)');
  }

  // --- 5) Registro rechazado (409): no se guarda nada ---------------------
  {
    const env = cargar('veci-red2-0-abc123-pro-int.vercel.app', [
      { status: 409, cuerpo: { detail: 'El correo electrónico ya está registrado' } },
    ]);
    const usuario = await env.win.VeciRed.users.registerFromForm(formularioProfesional(true));
    assert.strictEqual(usuario, null);
    assert.strictEqual(env.llamadas.length, 1);
    assert.strictEqual(env.sessionStorage.getItem('vecired:token'), null);
    assert.strictEqual(env.sessionStorage.getItem('vecired:user'), null);
    console.log('OK  registro rechazado: sin token ni sesión');
  }

  // --- 6) Login usa el backend del dominio y guarda el token ---------------
  {
    const env = cargar('veci-red2-0.vercel.app', [
      { status: 200, cuerpo: { token: 'TL', id: 7, nombre: 'X', rol: 'tech', perfil: 'certificado' } },
    ]);
    const u = await env.win.VeciRed.users.authenticate('x@prueba.cl', 'clave');
    assert.ok(u && u.id === 7);
    assert.strictEqual(env.llamadas[0].url, 'https://vecired20-production.up.railway.app/login');
    assert.strictEqual(JSON.parse(env.sessionStorage.getItem('vecired:token')), 'TL');
    console.log('OK  login: backend según dominio y token guardado');
  }
  console.log('\nTodas las pruebas del frontend pasaron.');
}

main().catch((e) => { console.error('FALLO:', e && e.stack || e); process.exit(1); });
