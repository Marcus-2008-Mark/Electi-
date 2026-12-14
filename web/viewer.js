/* Electi viewer: idea -> questions -> form fallback -> confirm -> poll -> GLB render.
   The GLB is written by app/exporter.py (solver mesh + von Mises vertex colours). */

"use strict";

const $ = (id) => document.getElementById(id);
let jobId = null;
let pollTimer = null;
let three = null; // {scene, camera, renderer, groups, legend, explodeNode}

function show(id) { $(id).classList.remove("hidden"); }
function hide(id) { $(id).classList.add("hidden"); }

async function postJson(url, body) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

async function sendIdea() {
  $("ideaError").textContent = "";
  const text = $("ideaText").value.trim();
  if (!text) { $("ideaError").textContent = "Describe the part first."; return; }
  try {
    const data = await postJson("/api/ideas", { text });
    jobId = data.job_id;
    renderQuestions(data.questions || []);
    if (data.llm_error) showForm();
    else hide("useForm");
    $("verdict").textContent = "";
  } catch (err) { $("ideaError").textContent = String(err.message || err); }
}

function renderQuestions(questions) {
  const box = $("questions");
  if (!questions.length) { box.innerHTML = "<b>No open questions - confirm below.</b>"; }
  else {
    box.innerHTML = "<b>I still need to know:</b><ol>" +
      questions.map((q) => "<li>" + escapeHtml(q) + "</li>").join("") + "</ol>";
  }
  show("questions");
  $("confirmSim").disabled = questions.length > 0;
}

function escapeHtml(s) {
  return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function showForm() {
  show("formFallback");
  if (!$("formJson").value.trim()) {
    $("formJson").value = JSON.stringify(
      { part_type: null, purpose: null, loads: [], dimensions: {}, mounts: [],
        max_temp_c: null, mass_limit_kg: null, budget: null, currency: null, environment: null },
      null, 1);
  }
}

async function sendFormJson() {
  $("formError").textContent = "";
  let answers;
  try { answers = JSON.parse($("formJson").value); }
  catch (err) { $("formError").textContent = "JSON error: " + err.message; return; }
  try {
    const data = await postJson(`/api/jobs/${jobId}/answers`, { answers });
    renderQuestions(data.questions || []);
  } catch (err) { $("formError").textContent = String(err.message || err); }
}

async function confirmSim() {
  try {
    await postJson(`/api/jobs/${jobId}/confirm`, {});
    hide("screen-idea");
    show("screen-progress");
    pollTimer = setInterval(poll, 2000);
    poll();
  } catch (err) { $("ideaError").textContent = String(err.message || err); }
}

async function poll() {
  try {
    const res = await fetch(`/api/jobs/${jobId}`);
    const data = await res.json();
    const stages = (await stageLines(data)) || [];
    $("progressText").textContent = "Stage: " + (stages.length ? stages[stages.length - 1] : "queued");
    $("stageList").innerHTML = stages.map((s) => `<li>${escapeHtml(s)}</li>`).join("");
    if (data.status === "done") { clearInterval(pollTimer); renderResult(data); }
    if (data.status === "failed") {
      clearInterval(pollTimer);
      hide("screen-progress");
      show("screen-error");
      $("errorText").textContent = data.error || "unknown error";
    }
  } catch (err) { /* transient network issue: keep polling */ }
}

async function stageLines(summary) {
  try {
    const res = await fetch(`/api/jobs/${jobId}/files/status.json`);
    if (!res.ok) return null;
    const status = await res.json();
    return status.stages.map((st) => st.stage + (st.detail && st.detail.size_mm != null ? ` @${st.detail.size_mm}mm` : ""));
  } catch (err) { return null; }
}

async function renderResult(summary) {
  hide("screen-progress");
  show("screen-result");
  $("verdict").textContent = "verdict: " + summary.verdict;
  $("verdict").className = summary.verdict || "";
  await loadStatusDetails();
  await loadGlb(`/api/jobs/${jobId}/files/${gltfName(summary)}`);
  const frame = $("reportFrame");
  frame.src = `/api/jobs/${jobId}/files/report.html`;
  frame.classList.remove("hidden");
}

function gltfName(summary) {
  const glb = (summary.files || []).find((f) => f.endsWith(".glb"));
  return glb || "part.glb";
}

async function loadStatusDetails() {
  try {
    const res = await fetch(`/api/jobs/${jobId}/files/status.json`);
    const status = await res.json();
    const mat = status.material ? `Material: ${status.material}` : "";
    const result = status.result || {};
    const sf = result.safety_factor ? ` | safety factor ${result.safety_factor.toFixed(2)}` : "";
    $("materialText").textContent = mat + sf +
      (result.max_vm_mpa ? ` | max von Mises ${result.max_vm_mpa.toFixed(1)} MPa` : "");
    const rows = (status.checks_summary || []).map((c) =>
      `<tr><td>${escapeHtml(c.name)}</td><td class="${escapeHtml(c.status)}">${escapeHtml(c.status)}</td><td>${escapeHtml(c.message)}</td></tr>`);
    $("checksTable").innerHTML =
      `<table><tr><th>Check</th><th>Status</th><th>Message</th></tr>${rows.join("")}</table>`;
  } catch (err) { /* details are optional */ }
}

/* ---------------- GLB parsing + Three.js scene ---------------- */

async function loadGlb(url) {
  const buf = await (await fetch(url)).arrayBuffer();
  const view = new DataView(buf);
  if (view.getUint32(0, true) !== 0x46546C67) throw new Error("not a GLB");
  let offset = 12;
  let gltf = null, bin = null;
  while (offset < buf.byteLength) {
    const len = view.getUint32(offset, true);
    const type = view.getUint32(offset + 4, true);
    const chunk = new Uint8Array(buf, offset + 8, len);
    if (type === 0x4E4F534A) gltf = JSON.parse(new TextDecoder().decode(chunk));
    if (type === 0x004E4942) bin = chunk;
    offset += 8 + len;
  }
  renderScene(gltf, bin, url);
}

function renderScene(gltf, bin, url) {
  const extras = (gltf.asset && gltf.asset.extras && gltf.asset.extras.electi) || {};
  const legend = extras.stress_legend || {};
  const canvas = $("canvas");
  if (three) {
    three.renderer.dispose();
    three = null;
  }
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
  renderer.setSize(canvas.clientWidth, canvas.clientHeight, false);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x0d0f13);
  const camera = new THREE.PerspectiveCamera(45, canvas.clientWidth / canvas.clientHeight, 0.1, 1e5);

  const groups = [];
  let centerMin = [1e9, 1e9, 1e9], centerMax = [-1e9, -1e9, -1e9];
  for (const node of gltf.nodes || []) {
    const mesh = gltf.meshes[node.mesh];
    const prim = mesh.primitives[0];
    const posAcc = gltf.accessors[prim.attributes.POSITION];
    const posView = gltf.bufferViews[posAcc.bufferView];
    const colAcc = gltf.accessors[prim.attributes.COLOR_0];
    const colView = gltf.bufferViews[colAcc.bufferView];
    const idxAcc = gltf.accessors[prim.indices];
    const idxView = gltf.bufferViews[idxAcc.bufferView];

    const positions = new Float32Array(bin.buffer, bin.byteOffset + posView.byteOffset, posAcc.count * 3);
    const colours = new Float32Array(bin.buffer, bin.byteOffset + colView.byteOffset, colAcc.count * 3);
    const indices = new Uint32Array(bin.buffer, bin.byteOffset + idxView.byteOffset, idxAcc.count);

    for (let i = 0; i < positions.length; i += 3) {
      for (let a = 0; a < 3; a++) {
        centerMin[a] = Math.min(centerMin[a], positions[i + a]);
        centerMax[a] = Math.max(centerMax[a], positions[i + a]);
      }
    }

    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    geometry.setAttribute("color", new THREE.BufferAttribute(colours, 3));
    geometry.setIndex(new THREE.BufferAttribute(indices, 1));
    geometry.computeVertexNormals();

    const material = new THREE.MeshStandardMaterial({
      vertexColors: true, metalness: 0.1, roughness: 0.55, side: THREE.DoubleSide,
    });
    const meshObj = new THREE.Mesh(geometry, material);
    const group = new THREE.Group();
    group.add(meshObj);
    group.userData = { base: node.translation || [0, 0, 0], part: (node.extras && node.extras.part) || {} };
    scene.add(group);
    groups.push(group);
  }
  three = { scene, camera, renderer, groups, materials: [groups.map((g) => g.children[0].material)] };

  // legend
  if (legend.ramp) {
    const grad = `linear-gradient(90deg, ${legend.ramp.join(", ")})`;
    $("legend").innerHTML =
      `<b>${escapeHtml(legend.measure || "von Mises")} (${escapeHtml(legend.unit || "MPa")})</b>` +
      `<div class="bar" style="background:${grad}"></div>` +
      `<div class="ends"><span>0</span><span>${legend.max_mpa != null ? legend.max_mpa.toFixed(1) : ""}</span></div>`;
    show("legend");
  }

  // camera framing + controls
  const center = [(centerMin[0] + centerMax[0]) / 2, (centerMin[1] + centerMax[1]) / 2, (centerMin[2] + centerMax[2]) / 2];
  const size = Math.max(centerMax[0] - centerMin[0], centerMax[1] - centerMin[1], centerMax[2] - centerMin[2]) || 100;
  const target = new THREE.Vector3(...center);
  let radius = size * 2.2, theta = Math.PI / 5, phi = Math.PI / 3;
  function placeCamera() {
    camera.position.set(
      target.x + radius * Math.sin(phi) * Math.cos(theta),
      target.y + radius * Math.cos(phi),
      target.z + radius * Math.sin(phi) * Math.sin(theta));
    camera.lookAt(target);
  }
  placeCamera();
  scene.add(new THREE.AmbientLight(0xffffff, 0.55));
  const key = new THREE.DirectionalLight(0xffffff, 0.8);
  key.position.set(size, size * 2, size);
  scene.add(key);

  function setView(name) {
    if (name === "top") { phi = 0.01; }
    else if (name === "front") { phi = Math.PI / 2; theta = 0; }
    else { phi = Math.PI / 3; theta = Math.PI / 5; }
    placeCamera();
  }
  $("viewSel").onchange = (e) => setView(e.target.value);
  $("resetView").onclick = () => { radius = size * 2.2; setView("iso"); $("viewSel").value = "iso"; };

  let dragging = false, lastX = 0, lastY = 0;
  canvas.addEventListener("pointerdown", (e) => { dragging = true; lastX = e.clientX; lastY = e.clientY; canvas.setPointerCapture(e.pointerId); });
  canvas.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    theta -= (e.clientX - lastX) * 0.01;
    phi = Math.min(Math.max(phi - (e.clientY - lastY) * 0.01, 0.01), Math.PI - 0.01);
    lastX = e.clientX; lastY = e.clientY;
    placeCamera();
  });
  canvas.addEventListener("pointerup", () => { dragging = false; });
  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    radius = Math.min(Math.max(radius * (1 + e.deltaY * 0.001), size * 0.5), size * 20);
    placeCamera();
  }, { passive: false });

  $("explode").oninput = (e) => {
    const t = parseFloat(e.target.value);
    for (const g of groups) {
      const b = g.userData.base;
      g.position.set(b[0] * t, b[1] * t, b[2] * t);
    }
  };
  $("stressToggle").onchange = (e) => {
    for (const g of groups) g.children[0].material.vertexColors = e.target.checked;
    for (const g of groups) g.children[0].material.needsUpdate = true;
  };

  const raycaster = new THREE.Raycaster();
  function pick(clientX, clientY) {
    const rect = canvas.getBoundingClientRect();
    const pointer = new THREE.Vector2(
      ((clientX - rect.left) / rect.width) * 2 - 1,
      -((clientY - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(pointer, camera);
    const hits = raycaster.intersectObjects(groups.flatMap((g) => g.children), false);
    const info = $("partinfo");
    if (hits.length) {
      const part = hits[0].object.parent.userData.part || {};
      info.textContent = [
        `part: ${part.name || "unnamed"}`,
        `material: ${part.material_id || "n/a"}`,
        `mass: ${part.mass_kg != null ? part.mass_kg.toFixed(4) + " kg" : "n/a"}`,
        `volume: ${part.volume_mm3 != null ? part.volume_mm3.toFixed(1) + " mm3" : "n/a"}`,
      ].join("\n");
      show("partinfo");
    } else { info.textContent = ""; hide("partinfo"); }
  }
  canvas.addEventListener("click", (e) => {
    if (!dragging) pick(e.clientX, e.clientY);
  });

  (function animate() {
    requestAnimationFrame(animate);
    renderer.render(scene, camera);
  })();
}

$("sendIdea").addEventListener("click", sendIdea);
$("formJsonSend").addEventListener("click", sendFormJson);
$("confirmSim").addEventListener("click", confirmSim);
$("useForm").addEventListener("click", showForm);
