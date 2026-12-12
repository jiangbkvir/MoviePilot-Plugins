import { importShared } from './__federation_fn_import-JrT3xvdd.js';
import { S as ScriptRunnerApp } from './ScriptRunnerApp-D8pFYjhN.js';

const {openBlock:_openBlock,createBlock:_createBlock} = await importShared('vue');


const _sfc_main = {
  __name: 'Page',
  props: {
  api: {
    type: Object,
    default: () => ({}),
  },
},
  emits: ['close'],
  setup(__props) {





return (_ctx, _cache) => {
  return (_openBlock(), _createBlock(ScriptRunnerApp, {
    api: __props.api,
    mode: "page",
    onClose: _cache[0] || (_cache[0] = $event => (_ctx.$emit('close')))
  }, null, 8, ["api"]))
}
}

};

export { _sfc_main as default };
