// Run only the pinned installation's local worker and reference validators, never the app.
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const crypto = require("node:crypto");
const {performance} = require("node:perf_hooks");
if (!process.env.SHENGYU_ASAR) {
  throw Error("Set SHENGYU_ASAR to the local Shengyu 0.6.1 resources/app.asar file.");
}
const pkg = fs.readFileSync(process.env.SHENGYU_ASAR);
if (crypto.createHash("sha256").update(pkg).digest("hex") !==
    "023b03a7f67ece50f0b90736b788ff1bd9b38908a161daef14e5a388c82b5c30") {
  throw Error("Expected Shengyu 0.6.1 pinned build");
}
const header = JSON.parse(pkg.toString("utf8",16,16+pkg.readUInt32LE(12)));
const read = name => {
  const {offset,size} = header.files.dist.files.assets.files[name];
  const start = 8+pkg.readUInt32LE(4)+Number(offset);
  return pkg.toString("utf8",start,start+size);
};
const out = path.join(__dirname, "_out");
const b = read("index-BUP9E0Kt.js");
const validators = vm.createContext({});
vm.runInContext(b.slice(235979,241203)+"\n"+b.slice(243844,244457),validators);
function check(name, duration) {
  const data=fs.readFileSync(path.join(out,name));
  validators.ou({size:data.length},"参考旋律");
  const notes=validators.qm(data.toString("utf8"));
  validators.Wr(notes,duration);
  console.log(name,data.length,notes.length,"ou/qm/Wr PASS");
}
async function yin(track) {
  const raw = fs.readFileSync(path.join(out,"vox"+track+".raw"));
  const samples = new Float32Array(raw.buffer,raw.byteOffset,raw.length/4);
  let result;
  const sandbox = {self:{postMessage:m=>{if(m.type !== "progress")result=m;}}, setTimeout};
  const worker = read("reference-analysis.worker-B92ZUQYy.js");
  vm.runInNewContext(worker,sandbox);
  const begin = performance.now();
  await sandbox.self.onmessage({data:{samples,sampleRate:16000,inputKind:"vocal"}});
  const wall_s = (performance.now()-begin)/1000;
  const {notes=[],...stats}=result.result || result.statistics;
  const report={...stats,wall_s,speed:stats.duration/wall_s,device:"CPU",
    peak_rss:process.resourceUsage().maxRSS*1024,count:notes.length,code:result.code||"OK"};
  // For diagnostics only, replay in a separate VM and observe pre-gate groups.
  // The timed worker and pass/fail outcome above use the untouched bundle.
  const trace={self:{postMessage(){}},setTimeout};
  vm.runInNewContext(worker.replace("=q(t),o=h.reduce", "=q(t),o=(self.groups=h).reduce"),trace);
  await trace.self.onmessage({data:{samples,sampleRate:16000,inputKind:"vocal"}});
  const groups=trace.self.groups;
  report.pre_gate=groups.length;
  report.neighbors=report.octave=0;
  for(let i=1;i<groups.length;i++){
    if(groups[i].start-groups[i-1].end>0.150001)continue;
    report.neighbors++;
    if(Math.abs(Math.abs(groups[i].midi-groups[i-1].midi)-12)<=1)report.octave++;
  }
  if (notes.length) {
    const name="yin"+track+".reference.json";
    const buf=JSON.stringify(notes);
    fs.writeFileSync(path.join(out,name),buf);
    report.bytes=Buffer.byteLength(buf);
    check(name,stats.duration);
  }
  fs.writeFileSync(path.join(out,"yin"+track+".json"),JSON.stringify(report,null,2));
  console.log(report);
}
const [task, track] = process.argv.slice(2);
if (task==="yin") yin(track).catch(e=>{console.error(e);process.exitCode=1;});
else if (task==="validate") {
  for(const n of [0,1]) {
    const {duration}=JSON.parse(fs.readFileSync(path.join(out,"mel"+n+"-directml.json")));
    for(const prefix of ["swift","crepe","yin"]) {
      const name=prefix+n+".reference.json";
      if(prefix==="yin"&&!fs.existsSync(path.join(out,name))) continue;
      check(name,duration);
    }
  }
} else throw Error("Specify yin 0, yin 1 or validate");
