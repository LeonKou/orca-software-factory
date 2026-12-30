// The parent mounts just the candidate and frozen steps into a private namespace.
const fs = require('node:fs');
const assert = require('node:assert/strict');
const {chromium} = require('/runtime');
const {version} = require('/runtime/package.json');
const cases = JSON.parse(fs.readFileSync('/plan.json', 'utf8'));
const entry = 'file:///app/index.html';
const result = {playwright:version, actions:[], behaviors:[], errors:[], result:'FAIL'};

async function drive(page, step) {
    const control = step.selector && page.locator(step.selector);
    switch (step.op) {
        case 'fill': await control.fill(step.value); break;
        case 'click': await control.click(); break;
        case 'press': await control.press(step.value); break;
        case 'reload': await page.reload(); break;
        case 'text':
            await control.waitFor({state:'visible'});
            assert.equal((await control.innerText()).trim(),step.value);
            break;
        case 'value': assert.equal(await control.inputValue(),step.value); break;
        case 'count': assert.equal(await control.count(),step.value); break;
        case 'checked': assert.equal(await control.isChecked(),step.value); break;
        default: throw Error('Unknown browser step');
    }
}

async function main() {
    const browser = await chromium.launch({headless:true});
    result.chromium = browser.version();
    const viewport = {width:1120,height:720};
    const context = await browser.newContext({viewport,offline:true,serviceWorkers:'block',
        locale:'zh-CN',recordVideo:{dir:'/out',size:viewport}});
    await context.tracing.start({screenshots:true,snapshots:true,sources:false});
    const page = await context.newPage();
    page.setDefaultTimeout(3000);
    page.on('pageerror',error=>result.errors.push(error.message.slice(0,250)));
    context.on('request',request=>{
        if (request.url()!==entry) result.errors.push('Unexpected request '+request.url().split(':')[0]);
    });
    context.on('page',popup=>{result.errors.push('Unexpected popup'); popup.close().catch(()=>{});});
    const video = page.video();
    try {
        await page.goto(entry);
        await page.evaluate(()=>document.fonts.ready);
        for (const test of cases) {
            const record = {id:test.id,check:test.check,start:result.actions.length,result:'FAIL'};
            result.behaviors.push(record);
            try {
                for (const step of test.steps) {
                    const action = {id:test.id,...step,at:Date.now(),result:'FAIL'};
                    result.actions.push(action);
                    await drive(page,step);
                    action.result='PASS';
                    if (['click','fill','press','reload'].includes(step.op)) await page.waitForTimeout(350);
                }
                assert.equal(page.url(),entry);
                assert.deepEqual(result.errors,[]);
                record.result='PASS';
            } finally {
                record.end=result.actions.length;
                record.screenshot=test.id+'.png';
                await page.screenshot({path:'/out/'+record.screenshot});
                await page.waitForTimeout(520);
            }
        }
        result.result='PASS';
    } catch (error) {
        result.error=String(error.message).slice(0,500);
    } finally {
        await context.tracing.stop({path:'/out/trace.zip'});
        await context.close();
        fs.renameSync(await video.path(),'/out/session.webm');
        await browser.close();
        fs.writeFileSync('/out/run.json',JSON.stringify(result,null,2));
    }
}
main().catch(error=>{console.error(error);process.exit(1);});
