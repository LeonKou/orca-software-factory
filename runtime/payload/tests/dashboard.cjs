// Run against an existing local Playwright cache, without starting an HTTP service.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { pathToFileURL } = require('node:url');
const { execFileSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const root = path.resolve(__dirname, '..');
const tools=path.resolve(root,'../../verified-tools-v1');
const dashboard = path.join(root, 'dashboard/index.html');
const output = path.join(root, 'reports/organization/browser');
const digest = file => createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const cli = (...args) => JSON.parse(execFileSync(path.join(root,'ai-org'),args,{encoding:'utf8'}));

process.env.PLAYWRIGHT_BROWSERS_PATH=path.join(tools,'browsers');

async function main() {
    const runtime = path.join(tools,'playwright-core');
    const { chromium } = require(runtime);
    const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'org-fonts-'));
    const env = {...process.env};
    const fonts = path.join(tools,'fonts');
    if (fs.existsSync(fonts) && fs.readdirSync(fonts).some(x=>x.startsWith('NotoSansSC'))) {
        env.FONTCONFIG_FILE = path.join(temp,'fonts.conf');
        fs.writeFileSync(env.FONTCONFIG_FILE,'<fontconfig><include>/etc/fonts/fonts.conf</include><dir>'+fonts+'</dir><cachedir>'+temp+'</cachedir></fontconfig>');
    }
    fs.mkdirSync(output,{recursive:true});
    const status = cli('org-status');
    const gate = cli('gate','LANTERN-001');
    const registry = JSON.parse(fs.readFileSync(path.join(root,'reports/organization/native.json'),'utf8'));
    const report = {at:new Date().toISOString(),playwright:require(path.join(runtime,'package.json')).version,
        url:pathToFileURL(dashboard).href,dashboard_sha256:digest(dashboard),offline:true,
        localFontDirectory:env.FONTCONFIG_FILE ? fonts : null,devices:[],errors:[],externalRequests:[],result:'FAIL'};
    let browser;
    try {
        browser = await chromium.launch({headless:true,env});
        report.chromium = browser.version();
        for (const viewport of [{width:1440,height:960},{width:390,height:844}]) {
            const context = await browser.newContext({viewport,offline:true,locale:'zh-CN'});
            const page = await context.newPage();
            page.setDefaultTimeout(5000);
            page.on('pageerror',error=>report.errors.push(error.message));
            page.on('request',r=>{if (!r.url().startsWith('file:')) report.externalRequests.push(r.url());});
            const device = {viewport,actions:[]};
            report.devices.push(device);
            await page.goto(report.url);
            await page.evaluate(()=>document.fonts.ready);
            assert.equal(await page.title(),'研发组织 · 控制台');
            const nav=page.locator('nav a');
            assert.equal(await nav.count(),10);
            const values=await page.locator('.stats strong').allTextContents();
            assert.deepEqual(values,[String(status.projects.length),status.native.verified+'/12',String(status.locks.length),String(status.metrics['本地待交接']),String(status.decisions.length)]);
            device.stats=values;
            const scrollWidth=await page.evaluate(()=>document.documentElement.scrollWidth);
            assert(scrollWidth<=viewport.width,'horizontal document overflow');
            const shot=async suffix=>{
                const file=path.join(output,viewport.width+'-'+suffix+'.png');
                await page.screenshot({path:file});
                device.actions.push({screenshot:path.basename(file),sha256:digest(file)});
            };
            await shot('overview');
            for (let i=0;i<10;i++) {
                const link=nav.nth(i);
                const label=await link.innerText();
                await link.click();
                assert.equal(new URL(page.url()).hash,'#s'+i);
                assert.equal(await page.locator('#s'+i+' h2').innerText(),label);
                assert(await page.locator('#s'+i+' h2').evaluate(e=>e.getBoundingClientRect().top<innerHeight));
                device.actions.push({navigate:label,section:i});
            }
            async function expand(section,text) {
                await nav.nth(section).click();
                const details=page.locator('#s'+section+' details').filter({has:page.locator('summary',{hasText:text})}).first();
                const toggle=details.locator('summary');
                await toggle.click();
                const content=details.locator('pre');
                assert(await content.isVisible());
                const data=JSON.parse(await content.innerText());
                await toggle.click();
                assert(!(await content.isVisible()));
                device.actions.push({openAndClose:text});
                return data;
            }
            const task=await expand(2,'LANTERN-001');
            assert.equal(task.head,gate.revision);
            assert.equal(task.events.at(-1).status,'READY_FOR_HANDOFF');
            assert(task.events.some(x=>x.status==='VERIFYING'));
            device.revision=task.head;
            const agent=await expand(3,'commander');
            assert.equal(agent.native.registered.length,registry.commander.registered.length);
            assert.equal((await expand(9,'autonomy')).night_shift.enabled,false);
            await nav.nth(5).click();
            const lanes=await page.locator('.lanes > article').allTextContents();
            assert.deepEqual(lanes.map(x=>x.split(' · ')[0]),['待规划','开发中','验证中','等待审批','已合并']);
            for (const id of ['LANTERN-001','TIDE-001']) {
                const card=page.locator('.media article').filter({hasText:id});
                const clip=card.locator('video');
                const expected=cli('gate',id);
                assert.equal(await clip.getAttribute('src'),'../'+expected.media['session.webm'].path);
                assert.equal(await card.locator('a[href="../'+expected.media['trace.zip'].path+'"]').count(),1);
                assert.equal(await card.locator('a[href="../'+expected.bombadil.files['regression.json'].path+'"]').count(),1);
                await clip.scrollIntoViewIfNeeded();
                const playback=await clip.evaluate(async video=>{
                    video.muted=true;
                    await video.play();
                    await new Promise(resolve=>setTimeout(resolve,420));
                    video.pause();
                    return {time:video.currentTime,width:video.videoWidth,height:video.videoHeight};
                });
                assert(playback.time>0 && playback.width>0 && playback.height>0);
                device.actions.push({id,playback});
            }
            await shot('video');
            const evidence=page.locator('.media a[href="../'+gate.evidence+'"]').first();
            await evidence.scrollIntoViewIfNeeded();
            await shot('evidence');
            await evidence.click();
            await page.waitForURL(pathToFileURL(path.join(root,gate.evidence)).href);
            const data=JSON.parse(await page.locator('body').innerText());
            assert.equal(data.result,'PASS');
            assert.equal(data.revision,task.head);
            assert.equal(data.task_id,'LANTERN-001');
            device.actions.push({readEvidence:gate.evidence,result:data.result});
            await page.goBack();
            await page.reload();
            assert.equal(await page.locator('section').count(),10);
            device.actions.push({backAndReload:true});
            await context.close();
        }
        assert.deepEqual(report.errors,[]);
        assert.deepEqual(report.externalRequests,[]);
        report.result='PASS';
    } catch (error) {
        report.errors.push(error.message);
        throw error;
    } finally {
        if (browser) await browser.close();
        fs.rmSync(temp,{recursive:true,force:true});
        fs.writeFileSync(path.join(output,'result.json'),JSON.stringify(report,null,2));
        console.log(report.result,report.chromium,report.devices.map(x=>x.actions.length));
    }
}
main().catch(error=>{console.error(error);process.exitCode=1;});
