import { importShared } from './__federation_fn_import-JrT3xvdd.js';

function unwrapResponse(response) {
  if (response && Object.prototype.hasOwnProperty.call(response, 'data') && response.success !== undefined) {
    return response.data
  }
  return response?.data ?? response
}

function cloneData(value) {
  return JSON.parse(JSON.stringify(value || {}))
}

function createTask(defaults = {}) {
  return {
    id: `local_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`,
    name: '未命名任务',
    enabled: false,
    cron: '0 8 * * *',
    type: 'py',
    timeout: defaults.timeout || 300,
    schedule_mode: 'cron',
    delay_seconds: defaults.delay_seconds || 0,
    run_count: defaults.run_count || 1,
    run_interval_seconds: defaults.run_interval_seconds || 0,
    script: '',
    script_config: {},
  }
}

function normalizeStatus(data = {}) {
  const config = data.config || {};
  const tasks = Array.isArray(data.tasks) ? data.tasks : (Array.isArray(config.tasks) ? config.tasks : []);
  return {
    config: {
      enabled: Boolean(config.enabled),
      notify: config.notify !== false,
      python_command: config.python_command || data.defaults?.python_command || '/opt/venv/bin/python',
      curl_command: config.curl_command || data.defaults?.curl_command || '/usr/bin/curl',
    },
    tasks: tasks.map(task => ({
      ...task,
      enabled: Boolean(task.enabled),
      type: task.type === 'interface' ? 'interface' : 'py',
      timeout: Number(task.timeout || data.defaults?.timeout || 300),
      schedule_mode: task.schedule_mode === 'delay' ? 'delay' : 'cron',
      delay_seconds: Number(task.delay_seconds ?? data.defaults?.delay_seconds ?? 0),
      run_count: Math.max(Number(task.run_count || data.defaults?.run_count || 1), 1),
      run_interval_seconds: Math.max(Number(task.run_interval_seconds ?? data.defaults?.run_interval_seconds ?? 0), 0),
      script_config: task.script_config && typeof task.script_config === 'object' ? task.script_config : {},
    })),
    records: Array.isArray(data.records) ? data.records : [],
    summary: data.summary || {},
    defaults: data.defaults || {},
  }
}

function statusColor(status) {
  return {
    success: 'success',
    failed: 'error',
    warning: 'warning',
    timeout: 'error',
    skipped: 'default',
  }[status] || 'default'
}

function statusText(status) {
  return {
    success: '成功',
    failed: '失败',
    warning: '警告',
    timeout: '超时',
    skipped: '跳过',
  }[status] || status || '-'
}

function typeText(type) {
  return type === 'interface' ? '接口' : 'py'
}

const _export_sfc = (sfc, props) => {
  const target = sfc.__vccOpts || sfc;
  for (const [key, val] of props) {
    target[key] = val;
  }
  return target;
};

const {createElementVNode:_createElementVNode,resolveComponent:_resolveComponent,createVNode:_createVNode,withCtx:_withCtx,openBlock:_openBlock,createBlock:_createBlock,createCommentVNode:_createCommentVNode,toDisplayString:_toDisplayString,createTextVNode:_createTextVNode,renderList:_renderList,Fragment:_Fragment,createElementBlock:_createElementBlock,unref:_unref,withModifiers:_withModifiers} = await importShared('vue');


const _hoisted_1 = { class: "scriptrunner-app" };
const _hoisted_2 = { class: "pa-4" };
const _hoisted_3 = { class: "text-h5 font-weight-bold" };
const _hoisted_4 = { class: "text-h5 font-weight-bold" };
const _hoisted_5 = { class: "text-h5 font-weight-bold" };
const _hoisted_6 = { class: "text-h5 font-weight-bold" };
const _hoisted_7 = { class: "d-flex flex-wrap align-center justify-space-between ga-3 mb-3" };
const _hoisted_8 = { class: "d-flex flex-wrap ga-2" };
const _hoisted_9 = { class: "d-flex flex-wrap align-center justify-space-between ga-3 w-100" };
const _hoisted_10 = { class: "d-flex align-center ga-3 flex-wrap min-w-0" };
const _hoisted_11 = { class: "font-weight-bold text-truncate task-title" };
const _hoisted_12 = { class: "text-caption text-medium-emphasis" };
const _hoisted_13 = { class: "d-flex flex-wrap justify-end ga-2" };
const _hoisted_14 = { class: "d-flex align-center justify-space-between ga-2 mb-2" };
const _hoisted_15 = { class: "text-subtitle-1 font-weight-bold text-truncate" };
const _hoisted_16 = { class: "record-meta" };
const _hoisted_17 = { class: "record-summary" };
const _hoisted_18 = { class: "record-detail" };

const {computed,onMounted,ref} = await importShared('vue');

const pluginBase = 'plugin/ScriptRunner';

const _sfc_main = {
  __name: 'ScriptRunnerApp',
  props: {
  api: {
    type: Object,
    default: () => ({}),
  },
  mode: {
    type: String,
    default: 'page',
  },
  hideToolbar: {
    type: Boolean,
    default: false,
  },
  initialConfig: {
    type: Object,
    default: () => ({}),
  },
},
  emits: ['save', 'close'],
  setup(__props, { expose: __expose, emit: __emit }) {

const props = __props;

const emit = __emit;

const loading = ref(false);
const saving = ref(false);
const running = ref(false);
const error = ref('');
const message = ref('');
const status = ref(normalizeStatus({}));
const expanded = ref([]);

const config = computed(() => status.value.config);
const tasks = computed(() => status.value.tasks);
const records = computed(() => status.value.records);
const summary = computed(() => status.value.summary);
const defaults = computed(() => status.value.defaults);
const hasApi = computed(() => props.api && typeof props.api.get === 'function' && typeof props.api.post === 'function');

function applyStatus(data) {
  status.value = normalizeStatus(data);
  if (!expanded.value.length && status.value.tasks.length) {
    expanded.value = [status.value.tasks[0].id];
  }
}

async function loadStatus() {
  if (!hasApi.value) {
    applyStatus({ config: props.initialConfig || {}, tasks: props.initialConfig?.tasks || [] });
    return
  }
  loading.value = true;
  error.value = '';
  try {
    const response = await props.api.get(`${pluginBase}/status`);
    applyStatus(unwrapResponse(response));
  } catch (err) {
    error.value = err?.message || '加载失败';
  } finally {
    loading.value = false;
  }
}

function buildPayload() {
  return {
    enabled: Boolean(config.value.enabled),
    notify: Boolean(config.value.notify),
    python_command: config.value.python_command,
    curl_command: config.value.curl_command,
    tasks: cloneData(tasks.value).map(task => ({
      ...task,
      schedule_mode: task.type === 'interface' && task.schedule_mode === 'delay' ? 'delay' : 'cron',
      delay_seconds: Number(task.delay_seconds || 0),
      run_count: Math.max(Number(task.run_count || 1), 1),
      run_interval_seconds: Math.max(Number(task.run_interval_seconds || 0), 0),
    })),
  }
}

async function saveConfig() {
  saving.value = true;
  error.value = '';
  message.value = '';
  try {
    if (!hasApi.value) {
      const payload = buildPayload();
      emit('save', payload);
      message.value = '配置已提交保存';
      return
    }
    const response = await props.api.post(`${pluginBase}/config`, buildPayload());
    const data = unwrapResponse(response);
    applyStatus(data);
    message.value = response?.message || '配置已保存';
  } catch (err) {
    error.value = err?.message || '保存失败';
  } finally {
    saving.value = false;
  }
}

async function createRemoteTask() {
  loading.value = true;
  error.value = '';
  message.value = '';
  try {
    if (!hasApi.value) {
      const task = createTask(defaults.value);
      status.value.tasks.unshift(task);
      expanded.value = [task.id];
      message.value = '已新增任务，保存后生效';
      return
    }
    const response = await props.api.post(`${pluginBase}/create_task`, {});
    const data = unwrapResponse(response);
    applyStatus(data);
    message.value = response?.message || '任务已新增';
    const taskId = response?.task_id || data?.tasks?.[0]?.id;
    if (taskId) expanded.value = [taskId];
  } catch (err) {
    const task = createTask(defaults.value);
    status.value.tasks.unshift(task);
    expanded.value = [task.id];
    message.value = '已新增本地任务，保存后生效';
  } finally {
    loading.value = false;
  }
}

async function deleteTask(task) {
  if (!task?.id) return
  const index = status.value.tasks.findIndex(item => item.id === task.id);
  if (index >= 0) status.value.tasks.splice(index, 1);
  if (hasApi.value && !String(task.id).startsWith('local_')) {
    try {
      const response = await props.api.post(`${pluginBase}/delete_task`, { task_id: task.id });
      const data = unwrapResponse(response);
      applyStatus(data);
    } catch (err) {
      error.value = err?.message || '删除失败';
    }
  }
}

async function runTask(task) {
  if (!task?.id) return
  if (!hasApi.value) {
    error.value = '配置弹窗内不能直接执行任务，请到详情页执行';
    return
  }
  running.value = true;
  error.value = '';
  message.value = '';
  try {
    await saveConfig();
    const response = await props.api.post(`${pluginBase}/run_task`, { task_id: task.id });
    message.value = response?.message || '任务已开始';
  } catch (err) {
    error.value = err?.message || '启动失败';
  } finally {
    running.value = false;
  }
}

async function runAll() {
  if (!hasApi.value) {
    error.value = '配置弹窗内不能直接执行任务，请到详情页执行';
    return
  }
  running.value = true;
  error.value = '';
  message.value = '';
  try {
    await saveConfig();
    const response = await props.api.post(`${pluginBase}/run_all`, {});
    message.value = response?.message || '已开始执行所有启用任务';
  } catch (err) {
    error.value = err?.message || '启动失败';
  } finally {
    running.value = false;
  }
}

function taskPlaceholder(task) {
  return task.type === 'interface' ? defaults.value.interface_placeholder : defaults.value.python_placeholder
}

function configFieldType(value) {
  if (typeof value === 'boolean') return 'boolean'
  if (typeof value === 'number') return 'number'
  if (value && typeof value === 'object') return 'json'
  return 'text'
}

function jsonConfigValue(task, key) {
  const value = task.script_config?.[key];
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2)
}

function updateJsonConfig(task, key, value) {
  try {
    task.script_config[key] = JSON.parse(value);
  } catch {
    task.script_config[key] = value;
  }
}

__expose({
  loadStatus,
  saveConfig,
  loading,
  saving,
});

onMounted(loadStatus);

return (_ctx, _cache) => {
  const _component_VSpacer = _resolveComponent("VSpacer");
  const _component_VBtn = _resolveComponent("VBtn");
  const _component_VToolbar = _resolveComponent("VToolbar");
  const _component_VAlert = _resolveComponent("VAlert");
  const _component_VCardText = _resolveComponent("VCardText");
  const _component_VCard = _resolveComponent("VCard");
  const _component_VCol = _resolveComponent("VCol");
  const _component_VRow = _resolveComponent("VRow");
  const _component_VSwitch = _resolveComponent("VSwitch");
  const _component_VTextField = _resolveComponent("VTextField");
  const _component_VChip = _resolveComponent("VChip");
  const _component_VExpansionPanelTitle = _resolveComponent("VExpansionPanelTitle");
  const _component_VCronField = _resolveComponent("VCronField");
  const _component_VSelect = _resolveComponent("VSelect");
  const _component_VTextarea = _resolveComponent("VTextarea");
  const _component_VExpansionPanelText = _resolveComponent("VExpansionPanelText");
  const _component_VExpansionPanel = _resolveComponent("VExpansionPanel");
  const _component_VExpansionPanels = _resolveComponent("VExpansionPanels");

  return (_openBlock(), _createElementBlock("div", _hoisted_1, [
    (!__props.hideToolbar)
      ? (_openBlock(), _createBlock(_component_VToolbar, {
          key: 0,
          density: "comfortable",
          class: "scriptrunner-toolbar"
        }, {
          default: _withCtx(() => [
            _cache[6] || (_cache[6] = _createElementVNode("div", { class: "text-h6 ms-3" }, "定时脚本运行", -1)),
            _createVNode(_component_VSpacer),
            _createVNode(_component_VBtn, {
              icon: "mdi-refresh",
              variant: "text",
              loading: loading.value,
              onClick: loadStatus
            }, null, 8, ["loading"]),
            _createVNode(_component_VBtn, {
              icon: "mdi-content-save",
              variant: "text",
              color: "primary",
              loading: saving.value,
              onClick: saveConfig
            }, null, 8, ["loading"]),
            _createVNode(_component_VBtn, {
              icon: "mdi-close",
              variant: "text",
              onClick: _cache[0] || (_cache[0] = $event => (emit('close')))
            })
          ]),
          _: 1
        }))
      : _createCommentVNode("", true),
    _createElementVNode("div", _hoisted_2, [
      (error.value)
        ? (_openBlock(), _createBlock(_component_VAlert, {
            key: 0,
            type: "error",
            variant: "tonal",
            density: "compact",
            class: "mb-3"
          }, {
            default: _withCtx(() => [
              _createTextVNode(_toDisplayString(error.value), 1)
            ]),
            _: 1
          }))
        : _createCommentVNode("", true),
      (message.value)
        ? (_openBlock(), _createBlock(_component_VAlert, {
            key: 1,
            type: "success",
            variant: "tonal",
            density: "compact",
            class: "mb-3"
          }, {
            default: _withCtx(() => [
              _createTextVNode(_toDisplayString(message.value), 1)
            ]),
            _: 1
          }))
        : _createCommentVNode("", true),
      _createVNode(_component_VRow, { dense: "" }, {
        default: _withCtx(() => [
          _createVNode(_component_VCol, {
            cols: "12",
            sm: "6",
            md: "3"
          }, {
            default: _withCtx(() => [
              _createVNode(_component_VCard, {
                variant: "tonal",
                color: "primary"
              }, {
                default: _withCtx(() => [
                  _createVNode(_component_VCardText, null, {
                    default: _withCtx(() => [
                      _cache[7] || (_cache[7] = _createElementVNode("div", { class: "text-caption" }, "任务总数", -1)),
                      _createElementVNode("div", _hoisted_3, _toDisplayString(summary.value.task_count || tasks.value.length), 1)
                    ]),
                    _: 1
                  })
                ]),
                _: 1
              })
            ]),
            _: 1
          }),
          _createVNode(_component_VCol, {
            cols: "12",
            sm: "6",
            md: "3"
          }, {
            default: _withCtx(() => [
              _createVNode(_component_VCard, {
                variant: "tonal",
                color: "success"
              }, {
                default: _withCtx(() => [
                  _createVNode(_component_VCardText, null, {
                    default: _withCtx(() => [
                      _cache[8] || (_cache[8] = _createElementVNode("div", { class: "text-caption" }, "启用任务", -1)),
                      _createElementVNode("div", _hoisted_4, _toDisplayString(summary.value.enabled_task_count || tasks.value.filter(item => item.enabled).length), 1)
                    ]),
                    _: 1
                  })
                ]),
                _: 1
              })
            ]),
            _: 1
          }),
          _createVNode(_component_VCol, {
            cols: "12",
            sm: "6",
            md: "3"
          }, {
            default: _withCtx(() => [
              _createVNode(_component_VCard, {
                variant: "tonal",
                color: "success"
              }, {
                default: _withCtx(() => [
                  _createVNode(_component_VCardText, null, {
                    default: _withCtx(() => [
                      _cache[9] || (_cache[9] = _createElementVNode("div", { class: "text-caption" }, "成功记录", -1)),
                      _createElementVNode("div", _hoisted_5, _toDisplayString(summary.value.success_count || 0), 1)
                    ]),
                    _: 1
                  })
                ]),
                _: 1
              })
            ]),
            _: 1
          }),
          _createVNode(_component_VCol, {
            cols: "12",
            sm: "6",
            md: "3"
          }, {
            default: _withCtx(() => [
              _createVNode(_component_VCard, {
                variant: "tonal",
                color: "error"
              }, {
                default: _withCtx(() => [
                  _createVNode(_component_VCardText, null, {
                    default: _withCtx(() => [
                      _cache[10] || (_cache[10] = _createElementVNode("div", { class: "text-caption" }, "失败/超时", -1)),
                      _createElementVNode("div", _hoisted_6, _toDisplayString(summary.value.failed_count || 0), 1)
                    ]),
                    _: 1
                  })
                ]),
                _: 1
              })
            ]),
            _: 1
          })
        ]),
        _: 1
      }),
      _createVNode(_component_VCard, {
        variant: "outlined",
        class: "mt-4"
      }, {
        default: _withCtx(() => [
          _createVNode(_component_VCardText, null, {
            default: _withCtx(() => [
              _createElementVNode("div", _hoisted_7, [
                _cache[14] || (_cache[14] = _createElementVNode("div", { class: "text-subtitle-1 font-weight-bold" }, "全局配置", -1)),
                _createElementVNode("div", _hoisted_8, [
                  _createVNode(_component_VBtn, {
                    color: "primary",
                    "prepend-icon": "mdi-plus",
                    loading: loading.value,
                    onClick: createRemoteTask
                  }, {
                    default: _withCtx(() => [...(_cache[11] || (_cache[11] = [
                      _createTextVNode("新增任务", -1)
                    ]))]),
                    _: 1
                  }, 8, ["loading"]),
                  _createVNode(_component_VBtn, {
                    color: "success",
                    "prepend-icon": "mdi-play-circle-outline",
                    loading: running.value,
                    onClick: runAll
                  }, {
                    default: _withCtx(() => [...(_cache[12] || (_cache[12] = [
                      _createTextVNode("运行全部", -1)
                    ]))]),
                    _: 1
                  }, 8, ["loading"]),
                  _createVNode(_component_VBtn, {
                    color: "primary",
                    variant: "tonal",
                    "prepend-icon": "mdi-content-save",
                    loading: saving.value,
                    onClick: saveConfig
                  }, {
                    default: _withCtx(() => [...(_cache[13] || (_cache[13] = [
                      _createTextVNode("保存配置", -1)
                    ]))]),
                    _: 1
                  }, 8, ["loading"])
                ])
              ]),
              _createVNode(_component_VRow, { dense: "" }, {
                default: _withCtx(() => [
                  _createVNode(_component_VCol, {
                    cols: "12",
                    sm: "6",
                    md: "3"
                  }, {
                    default: _withCtx(() => [
                      _createVNode(_component_VSwitch, {
                        modelValue: config.value.enabled,
                        "onUpdate:modelValue": _cache[1] || (_cache[1] = $event => ((config.value.enabled) = $event)),
                        label: "启用插件",
                        color: "primary",
                        "hide-details": ""
                      }, null, 8, ["modelValue"])
                    ]),
                    _: 1
                  }),
                  _createVNode(_component_VCol, {
                    cols: "12",
                    sm: "6",
                    md: "3"
                  }, {
                    default: _withCtx(() => [
                      _createVNode(_component_VSwitch, {
                        modelValue: config.value.notify,
                        "onUpdate:modelValue": _cache[2] || (_cache[2] = $event => ((config.value.notify) = $event)),
                        label: "发送通知",
                        color: "primary",
                        "hide-details": ""
                      }, null, 8, ["modelValue"])
                    ]),
                    _: 1
                  }),
                  _createVNode(_component_VCol, {
                    cols: "12",
                    md: "3"
                  }, {
                    default: _withCtx(() => [
                      _createVNode(_component_VTextField, {
                        modelValue: config.value.python_command,
                        "onUpdate:modelValue": _cache[3] || (_cache[3] = $event => ((config.value.python_command) = $event)),
                        label: "Python 命令",
                        density: "compact",
                        "hide-details": ""
                      }, null, 8, ["modelValue"])
                    ]),
                    _: 1
                  }),
                  _createVNode(_component_VCol, {
                    cols: "12",
                    md: "3"
                  }, {
                    default: _withCtx(() => [
                      _createVNode(_component_VTextField, {
                        modelValue: config.value.curl_command,
                        "onUpdate:modelValue": _cache[4] || (_cache[4] = $event => ((config.value.curl_command) = $event)),
                        label: "Curl 命令",
                        density: "compact",
                        "hide-details": ""
                      }, null, 8, ["modelValue"])
                    ]),
                    _: 1
                  })
                ]),
                _: 1
              })
            ]),
            _: 1
          })
        ]),
        _: 1
      }),
      _cache[23] || (_cache[23] = _createElementVNode("div", { class: "d-flex align-center justify-space-between mt-5 mb-3" }, [
        _createElementVNode("div", { class: "text-h6" }, "任务配置")
      ], -1)),
      (!tasks.value.length)
        ? (_openBlock(), _createBlock(_component_VAlert, {
            key: 2,
            type: "info",
            variant: "tonal"
          }, {
            default: _withCtx(() => [...(_cache[15] || (_cache[15] = [
              _createTextVNode("暂无任务，点击“新增任务”创建一张任务卡片。", -1)
            ]))]),
            _: 1
          }))
        : _createCommentVNode("", true),
      _createVNode(_component_VExpansionPanels, {
        modelValue: expanded.value,
        "onUpdate:modelValue": _cache[5] || (_cache[5] = $event => ((expanded).value = $event)),
        multiple: "",
        variant: "accordion"
      }, {
        default: _withCtx(() => [
          (_openBlock(true), _createElementBlock(_Fragment, null, _renderList(tasks.value, (task, index) => {
            return (_openBlock(), _createBlock(_component_VExpansionPanel, {
              key: task.id,
              value: task.id
            }, {
              default: _withCtx(() => [
                _createVNode(_component_VExpansionPanelTitle, null, {
                  default: _withCtx(() => [
                    _createElementVNode("div", _hoisted_9, [
                      _createElementVNode("div", _hoisted_10, [
                        _createVNode(_component_VChip, {
                          size: "small",
                          color: task.enabled ? 'success' : 'default',
                          variant: "tonal"
                        }, {
                          default: _withCtx(() => [
                            _createTextVNode(_toDisplayString(task.enabled ? '启用' : '停用'), 1)
                          ]),
                          _: 2
                        }, 1032, ["color"]),
                        _createElementVNode("span", _hoisted_11, _toDisplayString(task.name || `任务 ${index + 1}`), 1),
                        _createElementVNode("span", _hoisted_12, [
                          _createTextVNode(_toDisplayString(_unref(typeText)(task.type)) + " · ", 1),
                          (task.type === 'interface' && task.schedule_mode === 'delay')
                            ? (_openBlock(), _createElementBlock(_Fragment, { key: 0 }, [
                                _createTextVNode(" 延迟 " + _toDisplayString(task.delay_seconds || 0) + " 秒 ", 1)
                              ], 64))
                            : (_openBlock(), _createElementBlock(_Fragment, { key: 1 }, [
                                _createTextVNode(_toDisplayString(task.cron || '-'), 1)
                              ], 64))
                        ])
                      ]),
                      _createVNode(_component_VBtn, {
                        color: "success",
                        variant: "tonal",
                        size: "small",
                        "prepend-icon": "mdi-play",
                        class: "text-none",
                        loading: running.value,
                        onClick: _withModifiers($event => (runTask(task)), ["stop"])
                      }, {
                        default: _withCtx(() => [...(_cache[16] || (_cache[16] = [
                          _createTextVNode(" 运行此任务 ", -1)
                        ]))]),
                        _: 1
                      }, 8, ["loading", "onClick"])
                    ])
                  ]),
                  _: 2
                }, 1024),
                _createVNode(_component_VExpansionPanelText, null, {
                  default: _withCtx(() => [
                    _createVNode(_component_VRow, { dense: "" }, {
                      default: _withCtx(() => [
                        _createVNode(_component_VCol, {
                          cols: "12",
                          sm: "6",
                          md: "3"
                        }, {
                          default: _withCtx(() => [
                            _createVNode(_component_VSwitch, {
                              modelValue: task.enabled,
                              "onUpdate:modelValue": $event => ((task.enabled) = $event),
                              label: "启用任务",
                              color: "primary",
                              "hide-details": ""
                            }, null, 8, ["modelValue", "onUpdate:modelValue"])
                          ]),
                          _: 2
                        }, 1024),
                        _createVNode(_component_VCol, {
                          cols: "12",
                          sm: "6",
                          md: "3"
                        }, {
                          default: _withCtx(() => [
                            _createVNode(_component_VTextField, {
                              modelValue: task.name,
                              "onUpdate:modelValue": $event => ((task.name) = $event),
                              label: "任务名称",
                              density: "compact",
                              "hide-details": ""
                            }, null, 8, ["modelValue", "onUpdate:modelValue"])
                          ]),
                          _: 2
                        }, 1024),
                        (task.type !== 'interface' || task.schedule_mode === 'cron')
                          ? (_openBlock(), _createBlock(_component_VCol, {
                              key: 0,
                              cols: "12",
                              sm: "6",
                              md: "4"
                            }, {
                              default: _withCtx(() => [
                                _createVNode(_component_VCronField, {
                                  modelValue: task.cron,
                                  "onUpdate:modelValue": $event => ((task.cron) = $event),
                                  label: "执行 cron",
                                  placeholder: "5位cron表达式",
                                  density: "compact",
                                  "hide-details": ""
                                }, null, 8, ["modelValue", "onUpdate:modelValue"])
                              ]),
                              _: 2
                            }, 1024))
                          : _createCommentVNode("", true),
                        _createVNode(_component_VCol, {
                          cols: "12",
                          sm: "6",
                          md: "3"
                        }, {
                          default: _withCtx(() => [
                            _createVNode(_component_VSelect, {
                              modelValue: task.type,
                              "onUpdate:modelValue": $event => ((task.type) = $event),
                              label: "执行类型",
                              items: [{ title: 'py', value: 'py' }, { title: '接口', value: 'interface' }],
                              density: "compact",
                              "hide-details": ""
                            }, null, 8, ["modelValue", "onUpdate:modelValue"])
                          ]),
                          _: 2
                        }, 1024),
                        (task.type === 'interface')
                          ? (_openBlock(), _createBlock(_component_VCol, {
                              key: 1,
                              cols: "12",
                              sm: "6",
                              md: "3"
                            }, {
                              default: _withCtx(() => [
                                _createVNode(_component_VSelect, {
                                  modelValue: task.schedule_mode,
                                  "onUpdate:modelValue": $event => ((task.schedule_mode) = $event),
                                  label: "调度方式",
                                  items: [{ title: 'cron 定时', value: 'cron' }, { title: '延迟执行', value: 'delay' }],
                                  density: "compact",
                                  "hide-details": ""
                                }, null, 8, ["modelValue", "onUpdate:modelValue"])
                              ]),
                              _: 2
                            }, 1024))
                          : _createCommentVNode("", true),
                        (task.type === 'interface' && task.schedule_mode === 'delay')
                          ? (_openBlock(), _createBlock(_component_VCol, {
                              key: 2,
                              cols: "12",
                              sm: "6",
                              md: "3"
                            }, {
                              default: _withCtx(() => [
                                _createVNode(_component_VTextField, {
                                  modelValue: task.delay_seconds,
                                  "onUpdate:modelValue": $event => ((task.delay_seconds) = $event),
                                  modelModifiers: { number: true },
                                  label: "延迟秒数",
                                  type: "number",
                                  min: "0",
                                  density: "compact",
                                  "hide-details": ""
                                }, null, 8, ["modelValue", "onUpdate:modelValue"])
                              ]),
                              _: 2
                            }, 1024))
                          : _createCommentVNode("", true),
                        (task.type === 'interface')
                          ? (_openBlock(), _createBlock(_component_VCol, {
                              key: 3,
                              cols: "12",
                              sm: "6",
                              md: "3"
                            }, {
                              default: _withCtx(() => [
                                _createVNode(_component_VTextField, {
                                  modelValue: task.run_count,
                                  "onUpdate:modelValue": $event => ((task.run_count) = $event),
                                  modelModifiers: { number: true },
                                  label: "执行次数",
                                  type: "number",
                                  min: "1",
                                  density: "compact",
                                  "hide-details": ""
                                }, null, 8, ["modelValue", "onUpdate:modelValue"])
                              ]),
                              _: 2
                            }, 1024))
                          : _createCommentVNode("", true),
                        (task.type === 'interface')
                          ? (_openBlock(), _createBlock(_component_VCol, {
                              key: 4,
                              cols: "12",
                              sm: "6",
                              md: "3"
                            }, {
                              default: _withCtx(() => [
                                _createVNode(_component_VTextField, {
                                  modelValue: task.run_interval_seconds,
                                  "onUpdate:modelValue": $event => ((task.run_interval_seconds) = $event),
                                  modelModifiers: { number: true },
                                  label: "执行间隔秒",
                                  type: "number",
                                  min: "0",
                                  density: "compact",
                                  "hide-details": ""
                                }, null, 8, ["modelValue", "onUpdate:modelValue"])
                              ]),
                              _: 2
                            }, 1024))
                          : _createCommentVNode("", true)
                      ]),
                      _: 2
                    }, 1024),
                    (task.script_config && Object.keys(task.script_config).length)
                      ? (_openBlock(), _createBlock(_component_VCard, {
                          key: 0,
                          variant: "tonal",
                          class: "my-3"
                        }, {
                          default: _withCtx(() => [
                            _createVNode(_component_VCardText, null, {
                              default: _withCtx(() => [
                                _cache[17] || (_cache[17] = _createElementVNode("div", { class: "text-subtitle-2 mb-3" }, "脚本配置", -1)),
                                _createVNode(_component_VRow, { dense: "" }, {
                                  default: _withCtx(() => [
                                    (_openBlock(true), _createElementBlock(_Fragment, null, _renderList(task.script_config, (value, key) => {
                                      return (_openBlock(), _createBlock(_component_VCol, {
                                        key: `${task.id}_${key}`,
                                        cols: "12",
                                        md: configFieldType(value) === 'json' ? 12 : 4
                                      }, {
                                        default: _withCtx(() => [
                                          (configFieldType(value) === 'boolean')
                                            ? (_openBlock(), _createBlock(_component_VSwitch, {
                                                key: 0,
                                                modelValue: task.script_config[key],
                                                "onUpdate:modelValue": $event => ((task.script_config[key]) = $event),
                                                label: String(key),
                                                color: "primary",
                                                "hide-details": ""
                                              }, null, 8, ["modelValue", "onUpdate:modelValue", "label"]))
                                            : (configFieldType(value) === 'number')
                                              ? (_openBlock(), _createBlock(_component_VTextField, {
                                                  key: 1,
                                                  modelValue: task.script_config[key],
                                                  "onUpdate:modelValue": $event => ((task.script_config[key]) = $event),
                                                  modelModifiers: { number: true },
                                                  label: String(key),
                                                  type: "number",
                                                  density: "compact",
                                                  "hide-details": ""
                                                }, null, 8, ["modelValue", "onUpdate:modelValue", "label"]))
                                              : (configFieldType(value) === 'json')
                                                ? (_openBlock(), _createBlock(_component_VTextarea, {
                                                    key: 2,
                                                    "model-value": jsonConfigValue(task, key),
                                                    label: String(key),
                                                    rows: "4",
                                                    "auto-grow": "",
                                                    density: "compact",
                                                    "onUpdate:modelValue": $event => (updateJsonConfig(task, key, $event))
                                                  }, null, 8, ["model-value", "label", "onUpdate:modelValue"]))
                                                : (_openBlock(), _createBlock(_component_VTextField, {
                                                    key: 3,
                                                    modelValue: task.script_config[key],
                                                    "onUpdate:modelValue": $event => ((task.script_config[key]) = $event),
                                                    label: String(key),
                                                    density: "compact",
                                                    "hide-details": ""
                                                  }, null, 8, ["modelValue", "onUpdate:modelValue", "label"]))
                                        ]),
                                        _: 2
                                      }, 1032, ["md"]))
                                    }), 128))
                                  ]),
                                  _: 2
                                }, 1024)
                              ]),
                              _: 2
                            }, 1024)
                          ]),
                          _: 2
                        }, 1024))
                      : _createCommentVNode("", true),
                    _createVNode(_component_VTextarea, {
                      modelValue: task.script,
                      "onUpdate:modelValue": $event => ((task.script) = $event),
                      label: "脚本输入框",
                      placeholder: taskPlaceholder(task),
                      rows: "14",
                      "auto-grow": "",
                      class: "script-editor"
                    }, null, 8, ["modelValue", "onUpdate:modelValue", "placeholder"]),
                    _createElementVNode("div", _hoisted_13, [
                      _createVNode(_component_VBtn, {
                        color: "success",
                        variant: "tonal",
                        "prepend-icon": "mdi-play",
                        loading: running.value,
                        onClick: $event => (runTask(task))
                      }, {
                        default: _withCtx(() => [...(_cache[18] || (_cache[18] = [
                          _createTextVNode("运行此任务", -1)
                        ]))]),
                        _: 1
                      }, 8, ["loading", "onClick"]),
                      _createVNode(_component_VBtn, {
                        color: "error",
                        variant: "outlined",
                        "prepend-icon": "mdi-delete-outline",
                        onClick: $event => (deleteTask(task))
                      }, {
                        default: _withCtx(() => [...(_cache[19] || (_cache[19] = [
                          _createTextVNode("删除任务", -1)
                        ]))]),
                        _: 1
                      }, 8, ["onClick"])
                    ])
                  ]),
                  _: 2
                }, 1024)
              ]),
              _: 2
            }, 1032, ["value"]))
          }), 128))
        ]),
        _: 1
      }, 8, ["modelValue"]),
      _cache[24] || (_cache[24] = _createElementVNode("div", { class: "text-h6 mt-6 mb-3" }, "最近执行记录", -1)),
      _createVNode(_component_VRow, { dense: "" }, {
        default: _withCtx(() => [
          (!records.value.length)
            ? (_openBlock(), _createBlock(_component_VCol, {
                key: 0,
                cols: "12"
              }, {
                default: _withCtx(() => [
                  _createVNode(_component_VAlert, {
                    type: "info",
                    variant: "tonal"
                  }, {
                    default: _withCtx(() => [...(_cache[20] || (_cache[20] = [
                      _createTextVNode("暂无执行记录", -1)
                    ]))]),
                    _: 1
                  })
                ]),
                _: 1
              }))
            : _createCommentVNode("", true),
          (_openBlock(true), _createElementBlock(_Fragment, null, _renderList(records.value, (record) => {
            return (_openBlock(), _createBlock(_component_VCol, {
              key: `${record.task_id}_${record.time}`,
              cols: "12",
              md: "6",
              lg: "4"
            }, {
              default: _withCtx(() => [
                _createVNode(_component_VCard, {
                  variant: "outlined",
                  class: "record-card h-100"
                }, {
                  default: _withCtx(() => [
                    _createVNode(_component_VCardText, null, {
                      default: _withCtx(() => [
                        _createElementVNode("div", _hoisted_14, [
                          _createElementVNode("div", _hoisted_15, _toDisplayString(record.task_name || '未命名任务'), 1),
                          _createVNode(_component_VChip, {
                            size: "small",
                            color: _unref(statusColor)(record.status),
                            variant: "tonal"
                          }, {
                            default: _withCtx(() => [
                              _createTextVNode(_toDisplayString(_unref(statusText)(record.status)), 1)
                            ]),
                            _: 2
                          }, 1032, ["color"])
                        ]),
                        _createElementVNode("div", _hoisted_16, _toDisplayString(record.time || '-') + " · " + _toDisplayString(_unref(typeText)(record.type)) + " · " + _toDisplayString(record.duration || 0) + " 秒", 1),
                        _cache[22] || (_cache[22] = _createElementVNode("div", { class: "text-caption text-medium-emphasis mt-3" }, "摘要", -1)),
                        _createElementVNode("div", _hoisted_17, _toDisplayString(record.summary || '-'), 1),
                        (record.detail)
                          ? (_openBlock(), _createBlock(_component_VExpansionPanels, {
                              key: 0,
                              variant: "accordion",
                              class: "mt-3"
                            }, {
                              default: _withCtx(() => [
                                _createVNode(_component_VExpansionPanel, null, {
                                  default: _withCtx(() => [
                                    _createVNode(_component_VExpansionPanelTitle, null, {
                                      default: _withCtx(() => [...(_cache[21] || (_cache[21] = [
                                        _createTextVNode("运行详情", -1)
                                      ]))]),
                                      _: 1
                                    }),
                                    _createVNode(_component_VExpansionPanelText, null, {
                                      default: _withCtx(() => [
                                        _createElementVNode("pre", _hoisted_18, _toDisplayString(record.detail), 1)
                                      ]),
                                      _: 2
                                    }, 1024)
                                  ]),
                                  _: 2
                                }, 1024)
                              ]),
                              _: 2
                            }, 1024))
                          : _createCommentVNode("", true)
                      ]),
                      _: 2
                    }, 1024)
                  ]),
                  _: 2
                }, 1024)
              ]),
              _: 2
            }, 1024))
          }), 128))
        ]),
        _: 1
      })
    ])
  ]))
}
}

};
const ScriptRunnerApp = /*#__PURE__*/_export_sfc(_sfc_main, [['__scopeId',"data-v-d6546014"]]);

export { ScriptRunnerApp as S, _export_sfc as _ };
