import { importShared } from './__federation_fn_import-JrT3xvdd.js';
import { _ as _export_sfc, S as ScriptRunnerApp } from './ScriptRunnerApp-D8pFYjhN.js';

const {createElementVNode:_createElementVNode,resolveComponent:_resolveComponent,createVNode:_createVNode,withCtx:_withCtx,openBlock:_openBlock,createElementBlock:_createElementBlock} = await importShared('vue');


const _hoisted_1 = { class: "scriptrunner-config" };

const {ref} = await importShared('vue');


const _sfc_main = {
  __name: 'Config',
  props: {
  api: {
    type: Object,
    default: () => ({}),
  },
  initialConfig: {
    type: Object,
    default: () => ({}),
  },
},
  emits: ['save', 'close'],
  setup(__props, { emit: __emit }) {



const emit = __emit;
const appRef = ref(null);

return (_ctx, _cache) => {
  const _component_VSpacer = _resolveComponent("VSpacer");
  const _component_VBtn = _resolveComponent("VBtn");
  const _component_VToolbar = _resolveComponent("VToolbar");
  const _component_VDivider = _resolveComponent("VDivider");

  return (_openBlock(), _createElementBlock("div", _hoisted_1, [
    _createVNode(_component_VToolbar, {
      density: "comfortable",
      color: "transparent",
      class: "scriptrunner-toolbar"
    }, {
      default: _withCtx(() => [
        _cache[5] || (_cache[5] = _createElementVNode("div", { class: "text-h6 ms-3" }, "定时脚本运行", -1)),
        _createVNode(_component_VSpacer),
        _createVNode(_component_VBtn, {
          icon: "mdi-refresh",
          variant: "text",
          loading: appRef.value?.loading,
          onClick: _cache[0] || (_cache[0] = $event => (appRef.value?.loadStatus()))
        }, null, 8, ["loading"]),
        _createVNode(_component_VBtn, {
          icon: "mdi-content-save",
          variant: "text",
          color: "primary",
          loading: appRef.value?.saving,
          onClick: _cache[1] || (_cache[1] = $event => (appRef.value?.saveConfig()))
        }, null, 8, ["loading"]),
        _createVNode(_component_VBtn, {
          icon: "mdi-close",
          variant: "text",
          onClick: _cache[2] || (_cache[2] = $event => (emit('close')))
        })
      ]),
      _: 1
    }),
    _createVNode(_component_VDivider),
    _createVNode(ScriptRunnerApp, {
      ref_key: "appRef",
      ref: appRef,
      api: __props.api,
      "initial-config": __props.initialConfig,
      mode: "config",
      "hide-toolbar": "",
      onSave: _cache[3] || (_cache[3] = payload => emit('save', payload)),
      onClose: _cache[4] || (_cache[4] = $event => (emit('close')))
    }, null, 8, ["api", "initial-config"])
  ]))
}
}

};
const Config = /*#__PURE__*/_export_sfc(_sfc_main, [['__scopeId',"data-v-57612d74"]]);

export { Config as default };
