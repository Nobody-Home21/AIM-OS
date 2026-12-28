const assert=require('node:assert/strict'),fs=require('node:fs'),{JSDOM}=require('jsdom');
const html=fs.readFileSync(process.argv[2],'utf8').match(/CONTROL_HTML = r'''([\s\S]*?)'''/)[1];
const dom=new JSDOM(html,{url:'http://localhost',runScripts:'outside-only'}),w=dom.window;
let timers=0,cleared=0,confirmed=true,requests=[];
w.setInterval=()=>++timers;w.clearInterval=()=>cleared++;w.setTimeout=()=>0;w.confirm=()=>confirmed;
w.eval(html.match(/<script>([\s\S]*?)<\/script>/)[1].replace(/boot\(\);?\s*$/,'')+'\nwindow.markScheduling=()=>{schedulingDirty=true};window.resetPower=()=>{powerPending=false};key="fixture";snapshot={version:"fixture",workers:[]};toast=()=>{};api=async(path,options)=>window.mockApi(path,options);window.resetLibrechatChoice=()=>{librechatMethodChoice=null};');
let generation=0;
w.mockApi=async(path,options)=>{requests.push({path,options});if(path==='/aim/v05/jobs')return {items:[{state:'done',kind:'fixture',message:String(++generation)}]};if(path==='/aim/v33/security/api-key')return {configured:true,fingerprint:'fp'+generation};if(path==='/aim/v59/node/profile')return {role:'orchestrator',explicit:true,inference:false,scheduling:'independent'};if(path==='/aim/v48/security/ssh')return {items:[]};if(path.startsWith('/aim/v63/system/power/'))return {accepted:true};return {items:[]}};
(async()=>{
 w.document.getElementById('page-settings').classList.add('active');
 await w.renderSettings();let input=w.document.getElementById('newInterfaceKey'),confirm=w.document.getElementById('confirmInterfaceKey'),select=w.document.getElementById('nodeScheduling'),restart=w.document.getElementById('systemRestart');
 assert(restart&&w.document.getElementById('systemShutdown'));
 input.value='private-draft';confirm.value='private-draft';input.focus();input.setSelectionRange(2,7);
 select.value='distributed';select.dispatchEvent(new w.Event('change'));w.markScheduling();
 await Promise.all([w.renderSettings(),w.renderSettings()]);
 assert.equal(w.document.getElementById('newInterfaceKey'),input);assert.equal(w.document.activeElement,input);assert.equal(input.value,'private-draft');assert.equal(confirm.value,'private-draft');assert.equal(input.selectionStart,2);assert.equal(input.selectionEnd,7);
 assert.equal(w.document.getElementById('nodeScheduling'),select);assert.equal(select.value,'distributed');assert.equal(w.document.getElementById('systemRestart'),restart);
 assert.equal(generation,2);assert(w.document.getElementById('page-settings').textContent.includes('fp2'));
 assert(![...Array(w.sessionStorage.length)].map((_,i)=>w.sessionStorage.getItem(w.sessionStorage.key(i))).join('').includes('private-draft'));
 w.startRefreshTimer();w.startRefreshTimer();assert.equal(timers,1);
 confirmed=false;await w.systemPower('restart');assert(!requests.some(r=>r.path.includes('/system/power/')));confirmed=true;
 await w.systemPower('shutdown');let power=requests.filter(r=>r.path.includes('/system/power/'));assert.equal(power.length,1);assert.equal(JSON.parse(power[0].options.body).confirmation,'SHUTDOWN');assert(w.document.getElementById('systemRestart').disabled);assert(w.document.getElementById('systemShutdown').disabled);assert(w.document.getElementById('powerStatus').textContent.includes('Shutdown scheduled'));assert.equal(cleared,1);
 await w.systemPower('restart');assert.equal(requests.filter(r=>r.path.includes('/system/power/')).length,1);
 w.resetPower();
 w.mockApi=async(path,options)=>{requests.push({path,options});if(path.includes('/interfaces-agents'))return {items:[{id:'librechat',name:'LibreChat',installed:false,summary:'Worker broker chat',install_method:'docker',requires_runtime:'docker'}]};return {items:[]}};
 await w.renderApps();assert(w.document.getElementById('page-apps').textContent.includes('LibreChat'));
<<<<<<< Updated upstream
 await w.experienceAction('librechat','install');assert.equal(JSON.parse(requests.find(r=>r.path.includes('/librechat/install')).options.body).method,'docker');
 console.log('22 Settings/app UI checks passed: persistent inputs/focus/selection, scheduling draft, coalesced refresh, live metadata, memory-only secrets, timer, power confirmation/dispatch/pending state, LibreChat listing and Docker action');dom.window.close();
=======
 let card=w.document.querySelector('#page-apps .detailcard');assert.equal(card.querySelector('#librechatMethod').value,'native');assert(card.textContent.includes('llama.cpp is installed'));
 await w.experienceAction('librechat','install');let installReq=requests.find(r=>r.path.includes('/librechat/install'));assert.equal(JSON.parse(installReq.options.body).method,'native');
 libreRows[0].recommended_method='docker';libreRows[0].install_method='docker';w.selectLibrechatMethod('docker');await w.renderApps();
 card=w.document.querySelector('#page-apps .detailcard');assert.equal(card.querySelector('#librechatMethod').value,'docker');assert(card.textContent.includes('Docker'));
 await w.experienceAction('librechat','install','docker');
 const installs=requests.filter(r=>r.path.includes('/librechat/install'));assert.equal(JSON.parse(installs[installs.length-1].options.body).method,'docker');
 libreRows[0].runtime_conflict=true;libreRows[0].prerequisites_ready=false;libreRows[0].recommended_method='native';libreRows[0].install_method='native';libreRows[0].method_requirements={native:{installed:false,conflict:'ollama',runtime:'llama_cpp',label:'llama.cpp'},docker:{installed:false,conflict:'llama_cpp',runtime:'ollama',label:'Ollama',docker_auto_install:true}};
 w.resetLibrechatChoice();await w.renderApps();
 card=w.document.querySelector('#page-apps .detailcard');assert.equal(card.querySelector('#librechatMethod').value,'native');assert(card.querySelector('button').disabled);assert(card.textContent.includes('Ollama is also installed. Uninstall Ollama before using llama.cpp.'));
 w.selectLibrechatMethod('docker');await w.renderApps();
 card=w.document.querySelector('#page-apps .detailcard');assert.equal(card.querySelector('#librechatMethod').value,'docker');assert(card.querySelector('button').disabled);assert(card.textContent.includes('llama.cpp is also installed. Uninstall llama.cpp before using Ollama.'));
 console.log('25 Settings/app UI checks passed: persistent inputs/focus/selection, scheduling draft, coalesced refresh, live metadata, memory-only secrets, timer, power confirmation/dispatch/pending state, LibreChat native/Docker method selection and runtime-conflict states');dom.window.close();
>>>>>>> Stashed changes
})().catch(e=>{console.error(e);dom.window.close();process.exit(1)});
