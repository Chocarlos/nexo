// Source-build Electron QA. Uses real preload/IPC/Python, isolated data, and a loopback model fixture.
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {mkdtemp,mkdir,writeFile} from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {startQaModel} from './desktop_qa_model.mjs';
import {checkMatrix,MATRIX_SIZES} from './desktop_qa_matrix.mjs';
const root=path.resolve(import.meta.dirname,'..');
const require=createRequire(path.join(root,'desktop/package.json'));
const {_electron,expect}=require('@playwright/test');
const AxeBuilder=require('@axe-core/playwright').default;
const profile=await mkdtemp(path.join(os.tmpdir(),'nexo-intensive-'));
const out=path.join(profile,'evidence'); await mkdir(out);
const project=await mkdtemp(path.join(os.tmpdir(),'nexo-intensive-project-'));
await writeFile(path.join(project,'sample.py'),'def answer():\n    return 42\n');
await writeFile(path.join(project,'test_sample.py'),'from sample import answer\n\ndef test_answer():\n    assert answer() == 42\n');
const note=path.join(profile,'qa-note.txt');await writeFile(note,'QA_ATTACHMENT_NOTE: archivo adjunto de prueba.');
const png=path.join(profile,'qa-image.png');await writeFile(png,Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=','base64'));
const model=await startQaModel({models:["qa-local:latest",...Array.from({length:8},(_,i)=>`qa-extra-${i}:latest`)]});
const env={...process.env,APPDATA:path.join(profile,'roaming'),LOCALAPPDATA:path.join(profile,'local'),NEXO_DATA_HOME:path.join(profile,'data'),NEXO_DATA_DIR:path.join(profile,'data'),NEXO_LICENSE_FILE:path.join(profile,'license.json'),NEXO_ALLOW_CLOUD_FALLBACK:'0',NEXO_BRIDGE_WARM_ISOLATION:'0',NEXO_GRAPH_ENABLED:'1',OLLAMA_BASE_URL:model.baseUrl,NEXO_RENDERER_URL:process.env.NEXO_QA_RENDERER_URL??'http://127.0.0.1:5178'};
if (process.env.NEXO_QA_PYTHON) env.NEXO_PYTHON=process.env.NEXO_QA_PYTHON;
for(const key of ['ELECTRON_RUN_AS_NODE','NODE_OPTIONS'])delete env[key];
for(const dir of ['roaming','local','data'])await mkdir(path.join(profile,dir));
const local={provider:'ollama',model:'missing-default:latest',enabled:true,max_context_tokens:8192,max_output_tokens:256};
env.NEXO_MODELS_FILE=path.join(profile,'models.json');
await writeFile(env.NEXO_MODELS_FILE,JSON.stringify({model_selection:{mode:'auto',default_backend:'local_default',fallback_order:['local_default','local_fast'],allow_runtime_switching:true},local_default:local,local_fast:local,cloud_fallback:{...local,enabled:false,provider:'none'}}));
const report={profile,project,source:root,checks:[],failures:[],pageErrors:[],accessibility:[],screenshots:[]};
let app,page;
const capture=async name=>{await page.screenshot({path:path.join(out,name),animations:'disabled'});report.screenshots.push(name);if(name.startsWith('matrix-')&&report.screenshots.length%10===0)console.log('MATRIX',report.screenshots.length);};
const audit=async surface=>{await page.evaluate(async()=>{await document.fonts.ready;await new Promise(r=>setTimeout(r,350));});const r=await new AxeBuilder({page}).setLegacyMode().withTags(['wcag2a','wcag2aa','wcag21aa']).analyze();report.accessibility.push({surface,violations:r.violations.map(v=>({id:v.id,impact:v.impact,nodes:v.nodes.map(n=>n.target)}))});};
const probe=async(name,fn)=>{try{await fn();report.checks.push(name);console.log('PASS',name);}catch(e){report.failures.push({name,error:e.stack});console.log('FAIL',name,e.message.slice(0,600));await capture('failure-'+report.failures.length+'.png').catch(()=>{});await page.keyboard.press('Escape').catch(()=>{});await page.waitForTimeout(250);}};
async function launch(){app=await _electron.launch({executablePath:require('electron'),args:[path.join(root,'desktop/dist-electron/main.js'),'--user-data-dir='+profile],cwd:root,env,timeout:30000});page=undefined;const deadline=Date.now()+30000;while(!page&&Date.now()<deadline){page=app.windows().find(p=>p.url().startsWith(env.NEXO_RENDERER_URL));if(!page)await new Promise(r=>setTimeout(r,100));}assert(page,'Application window did not appear');page.on('pageerror',e=>report.pageErrors.push(e.message));await page.waitForLoadState('domcontentloaded');await expect(page.locator('#prompt-home')).toBeVisible({timeout:30000});await page.evaluate(()=>{window.__qaEvents=[];window.nexo.onEvent(e=>window.__qaEvents.push(e));});}
async function choosePaths(paths){await app.evaluate(({dialog},paths)=>{dialog.showOpenDialog=async()=>({canceled:paths.length===0,filePaths:paths});},paths);}
const events=()=>page.evaluate(()=>window.__qaEvents);
async function addFolder(){await page.getByRole('button',{name:'Adjuntar o añadir',exact:true}).click();await page.getByRole('menuitem',{name:/^Añadir carpeta de trabajo/}).click();}
console.log('EVIDENCE',out);
try{
 await launch();
 await probe('first run and complete Home composer',async()=>{await page.getByRole('button',{name:'Saltar el asistente',exact:true}).click();await expect(page.getByRole('button',{name:/^Modelo y esfuerzo:/})).toBeVisible();await expect(page.getByRole('button',{name:'Adjuntar o añadir',exact:true})).toBeEnabled();await capture('home-controls.png');});
 await probe('Home attaches image and file; completed progress clears',async()=>{await choosePaths([note,png]);await page.getByRole('button',{name:'Adjuntar o añadir',exact:true}).click();await page.getByRole('menuitem',{name:/^Adjuntar archivos/}).click();await expect(page.locator('.attachment-list li')).toHaveCount(2,{timeout:20000});await expect(page.locator('.attachment-operations')).toHaveCount(0,{timeout:10000});await capture('home-attachments.png');});
 await probe('Home first turn Auto uses installed discovery despite missing default',async()=>{await page.locator('#prompt-home').fill('Resume brevemente el archivo adjunto.');await page.getByRole('button',{name:'Enviar (Enter)',exact:true}).click();await expect.poll(async()=>(await events()).find(e=>e.type==='turn.end')?.status,{timeout:60000}).toBe('ok');assert(model.stats.requests.filter(r=>r.path==='/api/chat').every(r=>r.model!=='missing-default:latest'));await expect(page.getByText(/QA_STREAM_BEGIN respuesta local controlada/).first()).toBeVisible();await capture('home-turn-completed.png');});
 await probe('return Home starts fresh draft without old messages',async()=>{await page.locator('nav.rail').getByRole('button',{name:'Inicio',exact:true}).click();await expect(page.locator('#prompt-home')).toBeEditable({timeout:15000});await expect(page.locator('#prompt-home')).toHaveValue('');await page.locator('button.side-new').click();await expect(page.locator('textarea.cmp-input')).toBeEditable();});
 await probe('effort menu stays inside frame at minimum window and keyboard selects',async()=>{await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows().find(w=>!w.webContents.getURL().startsWith('devtools:')).setSize(900,600));await page.getByRole('button',{name:/^Modelo y esfuerzo:/}).click();await page.getByRole('menuitemradio',{name:/^Alto/}).first().scrollIntoViewIfNeeded();const geometry=await page.evaluate(()=>{const p=document.querySelector('.pop'),m=p.querySelector('.menu');return {pop:p.getBoundingClientRect().toJSON(),menu:m.getBoundingClientRect().toJSON(),scroll:m.scrollHeight,client:m.clientHeight};});report.effortGeometry=geometry;assert(geometry.menu.bottom<=geometry.pop.bottom-3);assert(geometry.scroll>geometry.client);await capture('effort-scrolled.png');await page.getByRole('menuitemradio',{name:/^Alto/}).first().click();await expect(page.getByRole('button',{name:/^Modelo y esfuerzo:/})).toContainText('Alto');});
 await probe('folder confirmation can be cancelled without backend request',async()=>{await choosePaths([project]);const before=(await events()).filter(e=>e.type==='tool.result'&&e.name==='add_working_directory').length;await addFolder();await page.getByRole('dialog',{name:'Añadir carpeta de trabajo',exact:true}).getByRole('button',{name:'Cancelar',exact:true}).click();await expect(page.getByRole('button',{name:'Autorizar carpeta',exact:true})).toHaveCount(0);assert.equal((await events()).filter(e=>e.type==='tool.result'&&e.name==='add_working_directory').length,before);});
 await probe('folder grant sets actual scope and returns idle',async()=>{await addFolder();await page.getByRole('button',{name:'Autorizar carpeta',exact:true}).click();await expect.poll(async()=>(await events()).some(e=>e.type==='conversation.scope'&&e.scope.primary_working_directory?.replaceAll('\\','/')===project.replaceAll('\\','/')),{timeout:20000}).toBe(true);await expect.poll(async()=>(await events()).filter(e=>e.type==='runtime.status').at(-1)?.status).toBe('idle');await capture('folder-authorized.png');});
 await probe('open as project then build usable code graph',async()=>{await page.getByRole('button',{name:'Menú de la aplicación',exact:true}).click();await page.getByRole('menuitem',{name:/^Abrir carpeta como proyecto/}).click();await page.getByRole('button',{name:'Autorizar carpeta',exact:true}).click();await expect.poll(async()=>(await events()).some(e=>e.type==='conversation.scope'&&e.scope.project_id),{timeout:20000}).toBe(true);await page.locator('nav.rail').getByRole('button',{name:'Grafo de código',exact:true}).click();await page.getByRole('button',{name:'Reconstruir',exact:true}).click();await expect.poll(async()=>(await events()).filter(e=>e.type==='graph.snapshot').some(e=>e.snapshot.nodes?.length>0),{timeout:20000}).toBe(true);await capture('graph-built.png');});
 if(!process.argv.includes('--workflow-only')) await probe('supported-size matrix all rail views light/dark es/en with axe',async()=>{MATRIX_SIZES.splice(0,MATRIX_SIZES.length,[1366,768],[1280,720],[1024,768],[900,600]);await checkMatrix({page,report,audit,capture});});
 report.checks=report.checks.map(text=>text.replace("with axe and measured contrast", "with axe"));
 report.modelRequests=model.stats.requests;
 report.controlEvents=(await events()).filter(e=>["tool.result","runtime.status","conversation.scope","error","graph.snapshot","turn.end"].includes(e.type));
 report.seriousAccessibility=report.accessibility.flatMap(a=>a.violations.filter(v=>['serious','critical'].includes(v.impact)).map(v=>({surface:a.surface,...v})));
}catch(e){report.failures.push({name:'setup',error:e.stack});}
finally{await writeFile(path.join(out,'report.json'),JSON.stringify(report,null,2));await app?.close();await model.close();}
console.log('REPORT',JSON.stringify({out,checks:report.checks,failures:report.failures,accessibility:report.seriousAccessibility?.length,pageErrors:report.pageErrors,matrix:report.matrix?.combinations}));
process.exitCode=report.failures.length||report.pageErrors.length||report.seriousAccessibility?.length?1:0;
