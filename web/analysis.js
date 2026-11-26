/* 据点容器分析：Three.js 程序化城堡视图。
   每个据点按真实要塞建模：台基、外城墙、城门、角楼、主堡、护城河，随星级增筑。
   模块（防护组件）与城防部位一一对应：点击后整段城防升起分离，配合右侧模块详情。
   仅工作于分析面板；战场沙盘仍由 app.js 的原生 SVG 负责。 */
(function () {
  "use strict";

  const THREE = window.THREE;
  if (!THREE) {
    window.Analyzer = { show() {}, select() {}, resize() {} };
    return;
  }

  const S = {
    canvas: null, renderer: null, scene: null, camera: null, root: null,
    items: [], id: null, masked: false, raf: 0, clock: null, onPick: null,
    yaw: 0.55, velY: 0, pitch: 0.46, dist: 6.2, wantDist: 6.2,
    dragging: false, moved: false, lastX: 0, lastY: 0,
    ray: null, hitVec: null, w: 0, h: 0,
    target: null,
  };

  const C = {
    stone: 0x67728a, stoneDark: 0x4b5566, roof: 0x30465c,
    wood: 0x8a5c36, earth: 0x1e2c24, plateau: 0x27342c,
    water: 0x2a5f78, locked: 0x1b2531, lockedRim: 0x35485a,
    done: 0x2f7a72, doneEm: 0x0e3a35,
    pick: 0x6fb6e8,
  };

  /* 据点主题：屋顶/饰件色相，与据点名称、地形、定位一一对应。
     仅做低多边形装饰，每主题新增网格 ≤ 8，单场景总开销可忽略。 */
  const THEME = {
    capital:  { roof: 0x6d3a26, trim: 0xd9a441 },   // 大城池：金饰重檐
    pass:     { roof: 0x3a4a63, trim: 0x9fb0c2 },   // 关隘：灰蓝崖壁
    watch:    { roof: 0x30465c, trim: 0xe0913c },   // 烽火/望塔：橙色灯火
    water:    { roof: 0x2a5f78, trim: 0x3fbec4 },   // 水寨/码头：青碧
    mine:     { roof: 0x4b4453, trim: 0xb98a3f },   // 矿洞/地道：暗紫岩 + 灯
    forge:    { roof: 0x35302c, trim: 0xe05a3a },   // 冶坊：炉火红
    granary:  { roof: 0x8a6a3a, trim: 0xd9a441 },   // 粮仓：暖木金
    ranch:    { roof: 0x6f5a3a, trim: 0x8a929c },   // 牧场：原木灰
    ruins:    { roof: 0x3a3f48, trim: 0x6d7f91 },   // 废墟：残灰
    altar:    { roof: 0x2f3b52, trim: 0xb07bd9 },   // 神坛：幽紫
    palisade: { roof: 0x5a4630, trim: 0x8a5c36 },   // 木寨坞堡：木色
    camp:     { roof: 0x4a5a3a, trim: 0x9b6bd9 },   // 军营：帐紫
    post:     { roof: 0x30465c, trim: 0x5b8ce0 },   // 驿站：驿蓝
    stone:    { roof: 0x30465c, trim: 0x8a929c },   // 默认石城
  };

  function themeOf(p) {
    const n = p.name || "";
    if (p.id === "p00" || p.capital) return "capital";
    if (p.gate) return "pass";
    if (p.star === 0 || /坛/.test(n)) return "altar";
    if (/硫磺|矿洞|地道|采石/.test(n)) return "mine";
    if (/冶坊/.test(n)) return "forge";
    if (/水寨|码头|古渡|渡江/.test(n)) return "water";
    if (/烽火|望塔|瞭望/.test(n)) return "watch";
    if (/粮|仓|辎重/.test(n)) return "granary";
    if (/牧马/.test(n)) return "ranch";
    if (/废墟/.test(n)) return "ruins";
    if (/寨|坞/.test(n)) return "palisade";
    if (/营/.test(n)) return "camp";
    if (/驿/.test(n)) return "post";
    return "stone";
  }

  function init() {
    if (S.renderer) return true;
    S.canvas = document.getElementById("an-canvas");
    if (!S.canvas) return false;
    try {
      S.renderer = new THREE.WebGLRenderer({ canvas: S.canvas, antialias: true, alpha: true });
    } catch (err) {
      return false;
    }
    S.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    if (THREE.sRGBEncoding) S.renderer.outputEncoding = THREE.sRGBEncoding;
    S.renderer.shadowMap.enabled = false;

    S.scene = new THREE.Scene();
    S.camera = new THREE.PerspectiveCamera(38, 1, 0.1, 100);
    S.target = new THREE.Vector3(0, 0.5, 0);

    S.scene.add(new THREE.HemisphereLight(0xb9d2ec, 0x0e1512, 0.6));
    const key = new THREE.DirectionalLight(0xfff2dd, 0.95);
    key.position.set(3.6, 5.4, 4.4);
    S.scene.add(key);
    const rim = new THREE.DirectionalLight(0x5aa9ff, 0.34);
    rim.position.set(-4.2, 1.6, -3.8);
    S.scene.add(rim);

    S.root = new THREE.Group();
    S.scene.add(S.root);
    S.ray = new THREE.Raycaster();
    S.hitVec = new THREE.Vector2();
    S.clock = new THREE.Clock();

    bindPointer();
    resize();
    loop();
    return true;
  }

  /* ---------- 建模小工具 ---------- */
  function mat(color, emissive, rough) {
    return new THREE.MeshStandardMaterial({
      color, emissive: emissive || 0x000000, metalness: 0.2,
      roughness: rough == null ? 0.78 : rough, flatShading: true,
    });
  }

  function box(parent, w, h, d, x, y, z, material) {
    const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), material);
    m.position.set(x, y, z);
    parent.add(m);
    return m;
  }

  function cyl(parent, rTop, rBot, h, x, y, z, material, seg) {
    const m = new THREE.Mesh(new THREE.CylinderGeometry(rTop, rBot, h, seg || 12), material);
    m.position.set(x, y, z);
    parent.add(m);
    return m;
  }

  function cone(parent, r, h, x, y, z, material, seg) {
    const m = new THREE.Mesh(new THREE.ConeGeometry(r, h, seg || 12), material);
    m.position.set(x, y, z);
    parent.add(m);
    return m;
  }

  /* 城垛：沿一段城墙顶部铺小方块 */
  function crenellate(parent, axis, len, fixed, y, material) {
    const n = Math.max(3, Math.round(len / 0.26));
    for (let i = 0; i < n; i++) {
      const p = -len / 2 + (i + 0.5) * (len / n);
      if (axis === "x") box(parent, 0.14, 0.14, 0.14, p, y, fixed, material);
      else box(parent, 0.14, 0.14, 0.14, fixed, y, p, material);
    }
  }

  function flag(parent, x, y, z, color) {
    const pole = mat(0x2b323c, 0x000000, 0.6);
    cyl(parent, 0.014, 0.014, 0.42, x, y + 0.21, z, pole, 6);
    const cloth = new THREE.Mesh(
      new THREE.PlaneGeometry(0.24, 0.14),
      new THREE.MeshStandardMaterial({ color, side: THREE.DoubleSide, roughness: 0.6 }),
    );
    cloth.position.set(x + 0.12, y + 0.34, z);
    parent.add(cloth);
  }

  function torus(parent, r, tube, x, y, z, material) {
    const m = new THREE.Mesh(new THREE.TorusGeometry(r, tube, 6, 28), material);
    m.rotation.x = Math.PI / 2;
    m.position.set(x, y, z);
    parent.add(m);
    return m;
  }

  /* 主题装饰：只加到根组 g（不进模块组），保持模块拾取语义不变 */
  function themeDecor(g, theme, D) {
    const { L, wallH, keepH, gateGap, wallT, th, masked } = D;
    const m = (c, em, r) => mat(masked ? C.locked : c, masked ? 0x000000 : (em || 0x000000), r);
    switch (theme) {
      case "capital":
        cone(g, 0.3, 0.2, 0, keepH + 0.46, 0, m(th.roof), 4);           // 重檐上层
        torus(g, 0.44, 0.018, 0, keepH + 0.08, 0, m(th.trim, 0x2a1c04, 0.5)); // 金腰带
        box(g, 0.72, 0.05, 0.3, 0, 0.03, L + 0.2, m(C.stoneDark));      // 门前御道台阶
        flag(g, -0.58, wallH + 0.28, L, th.trim);
        flag(g, 0.58, wallH + 0.28, L, th.trim);
        break;
      case "pass": {
        box(g, 0.5, wallH + 1.15, 0.95, -(gateGap / 2 + 0.42), (wallH + 1.15) / 2, L + 0.05, m(0x3d4a5c, 0, 0.9));
        box(g, 0.5, wallH + 1.15, 0.95, gateGap / 2 + 0.42, (wallH + 1.15) / 2, L + 0.05, m(0x3d4a5c, 0, 0.9));
        box(g, gateGap + 0.5, 0.14, 0.34, 0, wallH + 0.5, L, m(th.roof)); // 关楼顶层
        box(g, 0.05, 0.1, 0.02, -0.18, wallH * 0.55, L + 0.09, m(th.trim, 0x1a2634, 0.4));
        box(g, 0.05, 0.1, 0.02, 0.18, wallH * 0.55, L + 0.09, m(th.trim, 0x1a2634, 0.4));
        break;
      }
      case "watch":
        cyl(g, 0.15, 0.2, keepH + 0.42, -L * 0.45, (keepH + 0.42) / 2, -L * 0.45, m(C.stone));
        cone(g, 0.22, 0.2, -L * 0.45, keepH + 0.56, -L * 0.45, m(th.roof), 8);
        cyl(g, 0.09, 0.09, 0.05, -L * 0.45, keepH + 0.66, -L * 0.45, m(th.trim, 0x6b3a08, 0.5)); // 火盆
        break;
      case "water":
        box(g, 0.26, 0.04, L * 0.7, 0, 0.06, L * 1.12, m(th.roof, 0, 0.85));   // 栈桥
        box(g, 0.34, 0.1, 0.22, L * 0.5, 0.05, L * 1.3, m(C.wood));            // 泊船
        cyl(g, 0.03, 0.03, 0.24, -0.08, -0.06, L * 0.95, m(C.wood), 6);        // 桥桩
        cyl(g, 0.03, 0.03, 0.24, 0.08, -0.06, L * 1.25, m(C.wood), 6);
        break;
      case "mine":
        box(g, 0.5, 0.42, 0.34, L * 0.5, 0.16, -L * 0.55, m(0x141a20, 0, 1));  // 洞口
        box(g, 0.6, 0.1, 0.4, L * 0.5, 0.42, -L * 0.55, m(C.stoneDark));       // 洞楣
        cone(g, 0.14, 0.16, L * 0.2, 0.08, L * 0.4, m(th.trim, 0x1c1403, 0.7)); // 矿渣堆
        cyl(g, 0.016, 0.016, 0.34, -L * 0.55, 0.17, L * 0.3, m(0x2b323c), 6);  // 灯柱
        box(g, 0.07, 0.09, 0.07, -L * 0.55, 0.38, L * 0.3, m(th.trim, 0x4a3208, 0.5));
        break;
      case "forge":
        cyl(g, 0.08, 0.11, 0.8, L * 0.5, 0.4, -L * 0.5, m(C.stoneDark));       // 烟囱
        box(g, 0.2, 0.16, 0.2, L * 0.18, 0.08, L * 0.5, m(th.trim, 0x5a1c08, 0.5)); // 炉口
        box(g, 0.1, 0.09, 0.16, -L * 0.2, 0.05, L * 0.5, m(0x2b323c, 0, 0.6)); // 铁砧
        break;
      case "granary":
        cyl(g, 0.13, 0.15, 0.3, -L * 0.4, 0.15, L * 0.4, m(th.roof));          // 粮囤
        cone(g, 0.17, 0.12, -L * 0.4, 0.36, L * 0.4, m(C.wood), 8);
        cyl(g, 0.13, 0.15, 0.3, -L * 0.4 + 0.34, 0.15, L * 0.4, m(th.roof));
        cone(g, 0.17, 0.12, -L * 0.4 + 0.34, 0.36, L * 0.4, m(C.wood), 8);
        cone(g, 0.2, 0.22, L * 0.45, 0.11, L * 0.35, m(0x9a7f3f, 0, 0.95));    // 草垛
        break;
      case "ranch":
        for (let i = 0; i < 5; i++) {
          cyl(g, 0.018, 0.022, 0.26, -L * 0.7 + i * 0.34, 0.13, -L * 0.62, m(C.wood), 5);
        }
        box(g, 1.36, 0.025, 0.03, -L * 0.7 + 0.68, 0.2, -L * 0.62, m(C.wood));
        box(g, 0.3, 0.08, 0.14, L * 0.5, 0.04, L * 0.4, m(C.stoneDark));       // 饮马槽
        break;
      case "ruins":
        box(g, 0.4, wallH * 0.5, wallT, -L * 0.5, wallH * 0.25, L * 0.2, m(C.stone));
        box(g, wallT, wallH * 0.4, 0.36, L * 0.3, wallH * 0.2, -L * 0.5, m(C.stone));
        box(g, 0.1, 0.08, 0.1, -L * 0.2, 0.04, L * 0.5, m(C.stoneDark));
        box(g, 0.08, 0.06, 0.12, L * 0.5, 0.03, -L * 0.1, m(C.stoneDark));
        break;
      case "altar":
        cyl(g, 0.5, 0.56, 0.1, 0, 0.05, 0, m(C.stoneDark));                    // 祭台
        box(g, 0.14, 0.62, 0.1, 0, 0.41, 0, m(th.trim, 0x241030, 0.5));        // 石碑
        box(g, 0.1, 0.1, 0.1, 0.36, 0.15, 0.2, m(C.stone));
        box(g, 0.08, 0.08, 0.08, -0.34, 0.13, 0.24, m(C.stone));
        box(g, 0.09, 0.09, 0.09, 0.06, 0.14, -0.4, m(C.stone));
        break;
      case "palisade":
        for (let i = 0; i < 6; i++) {
          const a = Math.PI * 2 * i / 6 + 0.26;
          cone(g, 0.05, 0.24, Math.cos(a) * L * 1.18, 0.12, Math.sin(a) * L * 1.18, m(C.wood), 5);
        }
        break;
      case "camp":
        cone(g, 0.22, 0.3, -L * 0.4, 0.15, L * 0.35, m(th.roof), 4);           // 军帐
        cone(g, 0.18, 0.26, L * 0.35, 0.13, -L * 0.4, m(th.roof), 4);
        flag(g, L * 0.45, wallH + 0.1, L * 0.45, th.trim);
        cyl(g, 0.08, 0.1, 0.05, 0, 0.03, 0, m(th.trim, 0x5a2a08, 0.5));        // 篝火
        break;
      case "post":
        box(g, 0.3, 0.22, 0.06, L * 0.4, 0.3, L * 0.4, m(C.wood));             // 驿牌
        cyl(g, 0.1, 0.12, 0.14, -L * 0.4, 0.07, L * 0.45, m(C.stoneDark), 8);  // 驿井
        break;
      default:
        break;
    }
  }

  /* ---------- 城堡 ---------- */
  function buildCastle(point, masked) {
    clearScene();
    S.id = point.id;
    S.masked = !!masked;

    const star = Math.max(1, Math.min(5, point.star || 1));
    const scale = 0.92 + star * 0.06;
    const L = 1.62 + star * 0.14;       // 城墙边长的一半
    const wallH = 0.34 + star * 0.03;
    const wallT = 0.13;
    const theme = themeOf(point);
    const pal = THEME[theme] || THEME.stone;

    const g = S.root;

    // 台基与地面
    cyl(g, L * 1.34, L * 1.46, 0.16, 0, -0.08, 0,
      mat(masked ? C.locked : C.plateau, 0x000000, 0.9), 28);
    cyl(g, L * 1.5, L * 1.5, 0.05, 0, -0.18, 0,
      mat(masked ? 0x121a23 : C.earth, 0x000000, 1.0), 30);

    // 护城河：3★ 起出现；水寨/码头主题低星也有
    if (star >= 3 || theme === "water") {
      const moat = new THREE.Mesh(
        new THREE.TorusGeometry(L * 1.4, 0.055, 8, 44),
        mat(masked ? 0x16222c : C.water, masked ? 0x000000 : 0x0a2533, 0.35),
      );
      moat.rotation.x = Math.PI / 2;
      moat.position.y = -0.14;
      g.add(moat);
    }

    const moduleGroups = [];
    const matOf = (base) => mat(masked ? C.locked : base, 0x000000, 0.82);

    // 模块 1：外城墙（四面 + 城垛）
    const walls = new THREE.Group();
    const wallMat = matOf(theme === "palisade" || theme === "camp" ? 0x6b4a2e : C.stone);
    const gateGap = 0.56;
    const sideLen = (L * 2 - gateGap) / 2;
    // 后墙 / 左右墙
    box(walls, L * 2, wallH, wallT, 0, wallH / 2, -L, wallMat);
    box(walls, wallT, wallH, L * 2, -L, wallH / 2, 0, wallMat);
    box(walls, wallT, wallH, L * 2, L, wallH / 2, 0, wallMat);
    // 前墙留门洞
    box(walls, sideLen, wallH, wallT, -(gateGap + sideLen) / 2, wallH / 2, L, wallMat);
    box(walls, sideLen, wallH, wallT, (gateGap + sideLen) / 2, wallH / 2, L, wallMat);
    // 城垛
    crenellate(walls, "x", L * 2, -L, wallH + 0.07, wallMat);
    crenellate(walls, "z", L * 2, -L, wallH + 0.07, wallMat);
    crenellate(walls, "z", L * 2, L, wallH + 0.07, wallMat);
    crenellate(walls, "x", sideLen, -(gateGap + sideLen) / 2, wallH + 0.07, wallMat);
    crenellate(walls, "x", sideLen, (gateGap + sideLen) / 2, wallH + 0.07, wallMat);
    g.add(walls);
    moduleGroups.push(walls);

    // 模块 2：城门（门柱、门楣、木门、吊桥）
    const gate = new THREE.Group();
    const gateMat = matOf(C.stoneDark);
    const woodMat = matOf(C.wood);
    box(gate, 0.16, wallH + 0.24, 0.2, -gateGap / 2 - 0.04, (wallH + 0.24) / 2, L, gateMat);
    box(gate, 0.16, wallH + 0.24, 0.2, gateGap / 2 + 0.04, (wallH + 0.24) / 2, L, gateMat);
    box(gate, gateGap + 0.24, 0.16, 0.24, 0, wallH + 0.22, L, gateMat);
    box(gate, gateGap - 0.04, wallH - 0.04, 0.06, 0, (wallH - 0.04) / 2, L + 0.02, woodMat);
    box(gate, 0.42, 0.035, 0.34, 0, 0.02, L + 0.3, woodMat); // 吊桥
    g.add(gate);
    moduleGroups.push(gate);

    // 模块 3：四角楼（3 个模块时才独立成组）
    const towers = new THREE.Group();
    if ((point.modules || []).length >= 3) {
      const towerMat = matOf(C.stone);
      const roofMat = matOf(pal.roof);
      const rr = 0.2 + star * 0.012;
      const th = wallH + 0.34;
      [[-L, -L], [L, -L], [-L, L], [L, L]].forEach(([x, z]) => {
        cyl(towers, rr, rr * 1.08, th, x, th / 2, z, towerMat, 12);
        cone(towers, rr * 1.35, 0.3, x, th + 0.15, z, roofMat, 12);
      });
      g.add(towers);
      moduleGroups.push(towers);
    }

    // 主堡：始终存在，不属于任何模块
    const keepMat = masked ? mat(C.locked, 0x000000, 0.85) : mat(C.stoneDark, 0x000000, 0.8);
    const keepH = 0.72 + star * 0.05;
    box(g, 0.58, keepH, 0.58, 0, keepH / 2 + 0.02, 0, keepMat);
    cone(g, 0.46, 0.34, 0, keepH + 0.19, 0, masked ? mat(C.lockedRim) : mat(pal.roof), 4);
    if (!masked && theme !== "ruins" && theme !== "altar") {
      flag(g, 0, keepH + 0.36, 0, pal.trim);
    }

    // 模块索引绑定与状态着色
    const mods = point.modules || [];
    while (moduleGroups.length < mods.length) {
      const index = moduleGroups.length;
      const angle = (index - 3) * Math.PI * 2 / Math.max(1, mods.length - 3);
      const annex = new THREE.Group();
      box(annex, 0.32, wallH + 0.2, 0.32,
        Math.cos(angle) * L * 0.65, (wallH + 0.2) / 2,
        Math.sin(angle) * L * 0.65, matOf(C.stoneDark));
      g.add(annex);
      moduleGroups.push(annex);
    }
    S.items = moduleGroups.map((group, idx) => {
      group.traverse((o) => {
        o.userData.mi = idx;
        // 记录建模时的主题原色，供状态着色回退使用
        if (o.isMesh && o.material && o.material.color) {
          o.userData.baseColor = o.material.color.getHex();
          o.userData.baseEmissive = o.material.emissive ? o.material.emissive.getHex() : 0;
        }
      });
      const done = !!mods[idx] && !!mods[idx].by;
      const item = { group, idx, done, baseY: 0, extra: 0, sel: false };
      paint(item, false);
      return item;
    });

    // 未解析：整座城压暗 + 锁环
    if (masked) {
      const ring = new THREE.Mesh(
        new THREE.TorusGeometry(L * 1.62, 0.028, 8, 52),
        new THREE.MeshBasicMaterial({ color: 0x49627a, transparent: true, opacity: 0.75 }),
      );
      ring.rotation.x = Math.PI / 2;
      ring.position.y = wallH + 0.1;
      g.add(ring);
      S.ring = ring;
    } else {
      S.ring = null;
    }

    themeDecor(g, theme, { L, wallH, keepH, gateGap, wallT, th: pal, masked });

    g.scale.setScalar(scale);
    S.yaw = 0.55;
    S.velY = 0;
    S.pitch = 0.46;
    S.wantDist = 6.2;
  }

  /* 状态着色优先级：未解析锁定 > 选中 > 已解析 > 主题原色。
     原色回退保证各据点主题不被统一状态色抹平。 */
  function paint(item, selected) {
    const masked = S.masked;
    item.group.traverse((o) => {
      if (!o.isMesh || !o.material || !o.material.color) return;
      if (masked) {
        o.material.color.setHex(C.locked);
        if (o.material.emissive) o.material.emissive.setHex(0x000000);
        return;
      }
      if (selected) {
        o.material.color.setHex(C.pick);
        if (o.material.emissive) o.material.emissive.setHex(0x123044);
        return;
      }
      if (item.done) {
        o.material.color.setHex(C.done);
        if (o.material.emissive) o.material.emissive.setHex(C.doneEm);
        return;
      }
      o.material.color.setHex(o.userData.baseColor ?? C.stone);
      if (o.material.emissive) o.material.emissive.setHex(o.userData.baseEmissive || 0x000000);
    });
  }

  function clearScene() {
    if (!S.root) return;
    S.root.traverse((obj) => {
      if (obj.geometry) obj.geometry.dispose();
      if (obj.material) {
        if (Array.isArray(obj.material)) obj.material.forEach((m) => m.dispose());
        else obj.material.dispose();
      }
    });
    while (S.root.children.length) S.root.remove(S.root.children[0]);
    S.items = [];
    S.ring = null;
  }

  function refresh(point) {
    (point.modules || []).forEach((m, i) => {
      const item = S.items[i];
      if (!item) return;
      item.done = !!m.by;
      paint(item, item.sel);
    });
  }

  function show(point, opts) {
    if (!point) return;
    if (!init()) return;
    S.onPick = opts && opts.onPick;
    const masked = !!(opts && opts.masked);
    const countChanged = S.items.length !== (point.modules || []).length;
    if (S.id !== point.id || S.masked !== masked || countChanged || (opts && opts.rebuild)) {
      buildCastle(point, masked);
    } else {
      refresh(point);
    }
    resize();
  }

  function select(idx) {
    S.items.forEach((item) => {
      item.sel = item.idx === idx;
      item.extra = item.sel ? 0.46 + item.idx * 0.04 : 0;
      paint(item, item.sel);
    });
  }

  function resize() {
    if (!S.renderer) return;
    const box = S.canvas.parentElement.getBoundingClientRect();
    const w = Math.max(80, Math.floor(box.width));
    const h = Math.max(80, Math.floor(box.height));
    if (w === S.w && h === S.h) return;
    S.w = w; S.h = h;
    S.renderer.setSize(w, h, false);
    S.camera.aspect = w / h;
    S.camera.updateProjectionMatrix();
  }

  function bindPointer() {
    const c = S.canvas;
    c.addEventListener("pointerdown", (e) => {
      S.dragging = true;
      S.moved = false;
      S.lastX = e.clientX;
      S.lastY = e.clientY;
      c.setPointerCapture?.(e.pointerId);
    });
    c.addEventListener("pointermove", (e) => {
      if (!S.dragging) return;
      const dx = e.clientX - S.lastX;
      const dy = e.clientY - S.lastY;
      if (Math.abs(dx) + Math.abs(dy) > 3) S.moved = true;
      S.yaw += dx * 0.009;
      S.pitch = clamp(S.pitch + dy * 0.006, 0.16, 0.94);
      S.velY = dx * 0.0009;
      S.lastX = e.clientX;
      S.lastY = e.clientY;
    });
    const end = (e) => {
      if (S.dragging && !S.moved) pick(e);
      S.dragging = false;
      c.releasePointerCapture?.(e.pointerId);
    };
    c.addEventListener("pointerup", end);
    c.addEventListener("pointercancel", () => { S.dragging = false; });
    c.addEventListener("wheel", (e) => {
      e.preventDefault();
      S.wantDist = clamp(S.wantDist + e.deltaY * 0.004, 4.2, 9.0);
    }, { passive: false });
  }

  function pick(e) {
    if (S.masked) return;
    const rect = S.canvas.getBoundingClientRect();
    S.hitVec.x = ((e.clientX - rect.left) / rect.width) * 2 - 1;
    S.hitVec.y = -((e.clientY - rect.top) / rect.height) * 2 + 1;
    S.ray.setFromCamera(S.hitVec, S.camera);
    const hits = S.ray.intersectObjects(S.items.map((it) => it.group), true);
    if (!hits.length) return;
    const idx = hits[0].object.userData.mi;
    if (idx == null) return;
    const next = S.items[idx] && S.items[idx].sel ? -1 : idx;
    select(next);
    if (S.onPick) S.onPick(next);
  }

  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }

  const REDUCE_MOTION = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  function loop() {
    S.raf = requestAnimationFrame(loop);
    if (!S.renderer) return;
    // 分析面板隐藏时跳过渲染与动画，避免空转 GPU 开销
    if (S.canvas && S.canvas.offsetParent === null) return;
    const dt = Math.min(S.clock.getDelta(), 0.05);
    if (!S.dragging) {
      S.yaw += S.velY;
      S.velY *= 0.92;
      S.yaw += dt * (REDUCE_MOTION ? 0 : 0.06);
    }
    S.root.rotation.y += (S.yaw - S.root.rotation.y) * 0.2;

    S.dist += (S.wantDist - S.dist) * 0.16;
    const y = Math.sin(S.pitch) * S.dist + 0.35;
    const z = Math.cos(S.pitch) * S.dist;
    S.camera.position.set(0, y, z);
    S.camera.lookAt(S.target);

    S.items.forEach((item) => {
      const want = item.baseY + (item.extra || 0);
      item.group.position.y += (want - item.group.position.y) * 0.2;
    });
    if (S.ring) S.ring.rotation.z += dt * 0.6;

    S.renderer.render(S.scene, S.camera);
  }

  window.Analyzer = { show, select, resize };
})();
