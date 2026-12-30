import { always } from '@antithesishq/bombadil';
import { actions, extract, registerCustomAction } from '@antithesishq/bombadil/browser';

// The frozen negative case supplies only selectors and synthetic input values.
const invalid = registerCustomAction('invalidInput', async (document, window, sample) => {
    const state = () => JSON.stringify(sample.effects.map(effect => {
        if (effect.op === 'count') return document.querySelectorAll(effect.selector).length;
        const element = document.querySelector(effect.selector);
        if (effect.op === 'checked') return element.checked;
        if (effect.op === 'value') return element.value;
        return element.textContent.trim();
    }));
    const persisted = () => JSON.stringify(window.localStorage);
    const previousStorage = persisted();
    const before = state();
    const field = document.querySelector(sample.field);
    field.value = sample.value;
    field.dispatchEvent(new window.Event('input', {bubbles:true}));
    document.querySelector(sample.button).click();
    await new Promise(resolve => window.setTimeout(resolve, 180));
    document.documentElement.dataset.invalidOutcome =
        previousStorage === persisted() && before === state() &&
        document.querySelector(sample.feedback).textContent.trim() === sample.expected ? 'rejected' : 'accepted';
});
const outcome = extract(state => state.document.documentElement.dataset.invalidOutcome || 'untested');
export const rejectsInvalidInput = always(() => outcome.current !== 'accepted');
export const probes = actions(() => SAMPLES.map(sample => invalid(sample)));
