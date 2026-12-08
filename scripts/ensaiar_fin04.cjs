/** FIN-04: ensaio real pelo Lumora; não simula respostas. Ver docs/FIN-04.md.
 * npm install --prefix /tmp/fin04-browser playwright
 * FIN04_PLAYWRIGHT_MODULE=/tmp/fin04-browser/node_modules/playwright node scripts/ensaiar_fin04.cjs reads
 * Escritas exigem --allow-lab-writes. Cookies ficam exclusivamente em /tmp (0600).
 */
const fs = require('node:fs');
const path = require('node:path');
const { performance } = require('node:perf_hooks');
const { chromium } = require(process.env.FIN04_PLAYWRIGHT_MODULE || 'playwright');
const mode = process.argv[2] || 'reads';
if (!['reads', 'prepare', 'resume'].includes(mode)) throw new Error('Use reads, prepare ou resume.');
const base = process.env.FIN04_FRONT_URL || 'http://localhost:5173';
if (new URL(base).hostname !== 'localhost' && new URL(base).hostname !== '127.0.0.1') throw new Error('Ensaio restrito ao frontend local.');
if (mode !== 'reads' && !process.argv.includes('--allow-lab-writes')) throw new Error('Escritas exigem --allow-lab-writes e GLPI de laboratório.');
const output = process.env.FIN04_OUTPUT || `/tmp/fin04-${mode}.json`;
const statePath = '/tmp/fin04-private-browser-state.json';
const resumePath = '/tmp/fin04-pending.json';
const started = performance.now();
const report = {mode, origin: 'Lumora local → FastAPI real → GLPI laboratório', simulated: false,
  started_at: new Date().toISOString(), steps: []};
function save() {
 report.duration_seconds = +((performance.now()-started)/1000).toFixed(2);
 fs.writeFileSync(output, JSON.stringify(report, null, 2));
}
function check(condition, message) { if (!condition) throw new Error(message); }
(async()=>{
 // Aguarde a API antes de abrir a página: um GET de sessão durante o startup
 // pode fazer a UI interpretar a indisponibilidade como perda da sessão.
 let ready=false;
 for(let i=0;i<120;i++) {
  try { const r=await fetch(base+'/api/health',{signal:AbortSignal.timeout(1500)});
   if(r.ok && (await r.json()).adapter==='real') {ready=true;break;} } catch {}
  await new Promise(resolve=>setTimeout(resolve,1000));
 }
 check(ready,'API real indisponível: nenhuma decisão foi enviada.');
 const browser = await chromium.launch({executablePath:process.env.FIN04_BROWSER || '/usr/bin/brave-browser', headless:true, args:['--no-sandbox']});
 try {
 const context = await browser.newContext({viewport:{width:1280,height:900}, ...(mode === 'resume' ? {storageState:statePath} : {})});
 if (mode === 'resume') {
  const state = JSON.parse(fs.readFileSync(statePath));
  await context.addInitScript(({thread, origin})=>{if(location.origin===origin) sessionStorage.setItem('lumora.thread',thread);}, state.session);
 }
 const page = await context.newPage();
 async function open() {
  await page.goto(base);
  await page.locator('button.character').first().click({timeout:30000});
  await page.locator('textarea').waitFor();
 }
 async function say(text, route='messages') {
  const begin=performance.now();
  await page.locator('textarea').fill(text);
  const pending=page.waitForResponse(r=>r.url().endsWith('/'+route),{timeout:180000});
  await page.getByRole('button',{name:'Enviar mensagem'}).click();
  const response=await pending; const body=await response.json();
  const step={question:text,http:response.status(),seconds:+((performance.now()-begin)/1000).toFixed(2),reply:body.reply||null,error:body.error?.code||null};
  report.steps.push(step); save();
  console.log(JSON.stringify({question:text,http:step.http,type:step.reply?.type,status:step.reply?.answer_status||step.reply?.status,error:step.error,seconds:step.seconds}));
  await page.screenshot({path:`/tmp/fin04-${mode}-${report.steps.length}.png`,fullPage:true});
  return step;
 }
 if(mode === 'reads') {
  const scenarios=[
   ['Como configuro a VPN corporativa no Windows?'],
   ['Como configuro a VPN?','Windows'],
   ['Qual é a política de home office da empresa?'],
   ['Quantos chamados estão abertos no momento?'],
   ['Qual o status do chamado 42 e como configuro a VPN corporativa no Windows?'],
   ['A VPN cai depois de alguns segundos. Já aconteceu antes? O que resolveu?'],
  ];
  for(const turns of scenarios) {await open();for(const text of turns) await say(text);await page.evaluate(()=>sessionStorage.clear());}
 } else if(mode === 'prepare') {
  check(!fs.existsSync(resumePath),'Já existe uma prévia salva: confira o banco antes de preparar outra.');
  await open();
  const marker='FIN-04 fixture ensaio '+Date.now();report.marker=marker;
  const draft={title:marker,description:'Fixture técnica para demonstrar confirmação e retomada.',category:'Rede e Conectividade',requester:'fabio.andrade',priority:3};
  let s=await say('abrir chamado: '+JSON.stringify({...draft,title:marker+' CANCELADO'}));
  check(s.reply?.type==='preview','Prévia de cancelamento ausente.');
  s=await say('não','decisions');check(s.reply?.status==='cancelled','Cancelamento não concluído.');
  s=await say('abrir chamado: '+JSON.stringify(draft));check(s.reply?.type==='preview','Prévia pendente ausente.');
  const original=s.reply.action;
  s=await say('editar: Fixture técnica FIN-04 corrigida antes da aprovação.','decisions');
  check(s.reply?.type==='preview' && s.reply.action.version===original.version+1,'Edição não produziu nova versão.');
  const storage=await context.storageState();storage.session={thread:await page.evaluate(()=>sessionStorage.getItem('lumora.thread')),origin:new URL(base).origin};
  fs.writeFileSync(statePath,JSON.stringify(storage),{mode:0o600});fs.chmodSync(statePath,0o600);
  fs.writeFileSync(resumePath,JSON.stringify({marker,action:s.reply.action}),{mode:0o600});
  report.pending_action=s.reply.action;report.requires_api_restart=true;
 } else {
  const pending=JSON.parse(fs.readFileSync(resumePath));report.marker=pending.marker;
  await page.goto(base);await page.locator('textarea').waitFor({timeout:30000});
  const previews=await page.locator('pre.preview').allTextContents();
  check(previews.includes(pending.action.preview_text),'Texto da prévia recuperada difere da versão aprovada.');
  report.preview_exact_after_restart=true;save();
  let s=await say('sim','decisions');
  check(s.reply?.status==='succeeded' && s.reply.ticket_id,'Escrita não concluída: conferir GLPI, sem repetição automática.');
  report.created=s.reply;save();
  s=await say('adicionar acompanhamento: '+JSON.stringify({ticket_id:report.created.ticket_id,text:pending.marker+' acompanhamento público.'}));
  check(s.reply?.type==='preview','Prévia do acompanhamento ausente.');
  s=await say('sim','decisions');check(s.reply?.status==='succeeded','Acompanhamento não concluído: conferir Timeline, sem repetição automática.');
  report.followup=s.reply;save();
  await say('Quantos chamados estão abertos no momento?');
 }
 report.completed=true;save();
 } finally {save();await browser.close();}
})().catch(e=>{report.completed=false;report.failure=e.message;save();console.error(e.message);process.exitCode=1;});
