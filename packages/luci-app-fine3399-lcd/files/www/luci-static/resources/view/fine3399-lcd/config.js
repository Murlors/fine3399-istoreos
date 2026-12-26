'use strict';
'require view';
'require form';
'require uci';
'require rpc';
'require poll';
'require ui';

const callStatus = rpc.declare({
	object: 'luci.fine3399_lcd',
	method: 'status',
	params: ['meta'],
	expect: {}
});

const callFrame = rpc.declare({
	object: 'luci.fine3399_lcd',
	method: 'frame',
	params: ['hash'],
	expect: {}
});

const callPreview = rpc.declare({
	object: 'luci.fine3399_lcd',
	method: 'preview',
	params: ['page', 'seconds']
});

const callBacklight = rpc.declare({
	object: 'luci.fine3399_lcd',
	method: 'backlight',
	params: ['action', 'level']
});

const callUploadBg = rpc.declare({
	object: 'luci.fine3399_lcd',
	method: 'upload_bg',
	params: ['data']
});

const callClearBg = rpc.declare({
	object: 'luci.fine3399_lcd',
	method: 'clear_bg'
});

const PAGE_LABELS = {
	idle: '待机页 (时钟与主题)',
	transfer: '实时流量页 (双波形)',
	hardware: '硬件监控页 (温控与负载)',
	network: '网络摘要页 (IP 与今日统计)'
};

const TEMP_SLOT_OPTS = [
	['cpu_temp', 'CPU 温度'],
	['nvme_temp', 'NVMe 固态温度'],
	['gpu_temp', 'GPU 温度']
];

const BAR_SLOT_OPTS = [
	['cpu', 'CPU 占用率'],
	['ram', '内存占用率'],
	['ssd', 'NVMe 磁盘占用'],
	['overlay', 'Overlay 系统盘占用'],
	['fan', '风扇 PWM 档位']
];

const NET_ROW_OPTS = [
	['wan_ip', 'WAN 公网 IP'],
	['lan_ip', 'LAN 内网 IP'],
	['today', '今日累计流量 (↓/↑)'],
	['uptime', '系统运行时长 (天/时/分)'],
	['conns', '当前活跃连接数'],
	['iface', '当前出口接口名']
];

const PREVIEW_BUTTONS = [
	['auto', '自动恢复'],
	['idle', '待机'],
	['transfer', '传输'],
	['hardware', '硬件'],
	['network', '网络'],
	['wandown', '掉线'],
	['nocable', '拔线'],
	['hot', 'CPU 高温'],
	['nvmehot', 'NVMe 高温'],
	['diskfull', '磁盘满'],
	['svcdown', '服务异常']
];

function optLabel(list, key) {
	for (var i = 0; i < list.length; i++)
		if (list[i][0] === key) return list[i][1];
	return key;
}

function decodeRgb565ToCanvas(ctx, b64) {
	var bin = atob(b64);
	if (bin.length !== 25600) return false;
	var img = ctx.createImageData(160, 80);
	var d = img.data;
	for (var i = 0, p = 0; i < 25600; i += 2, p += 4) {
		var v = bin.charCodeAt(i) | (bin.charCodeAt(i + 1) << 8);
		d[p] = ((v >> 11) & 31) * 255 / 31;
		d[p + 1] = ((v >> 5) & 63) * 255 / 63;
		d[p + 2] = (v & 31) * 255 / 31;
		d[p + 3] = 255;
	}
	ctx.putImageData(img, 0, 0);
	return true;
}

function encodeCanvasToRgb565B64(ctx) {
	var data = ctx.getImageData(0, 0, 160, 80).data;
	var bytes = new Uint8Array(25600);
	for (var i = 0, p = 0; i < 25600; i += 2, p += 4) {
		var r = data[p], g = data[p + 1], b = data[p + 2];
		var v = ((r & 0xf8) << 8) | ((g & 0xfc) << 3) | (b >> 3);
		bytes[i] = v & 0xff;
		bytes[i + 1] = (v >> 8) & 0xff;
	}
	var chunks = [];
	for (var off = 0; off < bytes.length; off += 4096)
		chunks.push(String.fromCharCode.apply(null, bytes.subarray(off, off + 4096)));
	return btoa(chunks.join(''));
}

function applyCornerVignette(ctx) {
	var img = ctx.getImageData(0, 0, 160, 80);
	var d = img.data;
	for (var y = 0; y < 44; y++) {
		var vf = y / 44;
		for (var x = 0; x < 104; x++) {
			var a = Math.min(0.76, vf * (1 - x / 104) * 0.90);
			if (a <= 0.02) continue;
			var p = ((36 + y) * 160 + x) * 4;
			var inv = 1 - a;
			d[p] = Math.round(d[p] * inv + 6 * a);
			d[p + 1] = Math.round(d[p + 1] * inv + 10 * a);
			d[p + 2] = Math.round(d[p + 2] * inv + 22 * a);
		}
	}
	ctx.putImageData(img, 0, 0);
}

function buildCustomBgEditor(initialHasBg, onUploaded) {
	var state = {
		img: null,
		zoom: 1.0,
		offX: 0,
		offY: 0,
		pixel: 1,
		bright: 100,
		vignette: true,
		showClock: true,
		dragging: false,
		lastX: 0,
		lastY: 0
	};

	var canvas = E('canvas', {
		width: 160,
		height: 80,
		style: 'width:320px;max-width:100%;height:auto;aspect-ratio:2/1;image-rendering:pixelated;' +
			'border-radius:6px;border:1px solid rgba(128,128,128,.35);background:#070d16;cursor:grab;display:block;'
	});
	var ctx = canvas.getContext('2d', { willReadFrequently: true });
	var offCanvas = document.createElement('canvas');
	offCanvas.width = 160;
	offCanvas.height = 80;
	var offCtx = offCanvas.getContext('2d', { willReadFrequently: true });

	var msgEl = E('span', { style: 'font-size:12px;opacity:.8;margin-left:8px;' },
		initialHasBg ? '已保存自定义底图 (/etc/fine3399-lcd/custom_idle.rgb565)' : '未上传自定义底图（默认回退 Haruka 房间）');

	function renderBgTo(targetCtx, withMockClock) {
		targetCtx.fillStyle = '#070d16';
		targetCtx.fillRect(0, 0, 160, 80);
		if (!state.img) {
			targetCtx.fillStyle = '#6c859e';
			targetCtx.font = '10px monospace';
			targetCtx.fillText('SELECT IMAGE (160x80)', 16, 44);
			return;
		}
		var iw = state.img.naturalWidth || state.img.width;
		var ih = state.img.naturalHeight || state.img.height;
		var baseScale = Math.max(160 / iw, 80 / ih);
		var s = baseScale * state.zoom;
		var dw = iw * s, dh = ih * s;
		var dx = (160 - dw) / 2 + state.offX;
		var dy = (80 - dh) / 2 + state.offY;

		if (state.pixel > 1) {
			var sw = Math.max(16, Math.round(160 / state.pixel));
			var sh = Math.max(8, Math.round(80 / state.pixel));
			var tmp = document.createElement('canvas');
			tmp.width = sw;
			tmp.height = sh;
			var tctx = tmp.getContext('2d');
			tctx.imageSmoothingEnabled = true;
			tctx.drawImage(state.img, dx / state.pixel, dy / state.pixel, dw / state.pixel, dh / state.pixel);
			targetCtx.imageSmoothingEnabled = false;
			targetCtx.drawImage(tmp, 0, 0, sw, sh, 0, 0, 160, 80);
		} else {
			targetCtx.imageSmoothingEnabled = true;
			targetCtx.drawImage(state.img, dx, dy, dw, dh);
		}

		if (state.bright !== 100) {
			var im = targetCtx.getImageData(0, 0, 160, 80);
			var k = state.bright / 100;
			for (var i = 0; i < im.data.length; i += 4) {
				im.data[i] = Math.min(255, Math.round(im.data[i] * k));
				im.data[i + 1] = Math.min(255, Math.round(im.data[i + 1] * k));
				im.data[i + 2] = Math.min(255, Math.round(im.data[i + 2] * k));
			}
			targetCtx.putImageData(im, 0, 0);
		}

		if (state.vignette)
			applyCornerVignette(targetCtx);

		if (withMockClock) {
			targetCtx.fillStyle = 'rgba(6,10,22,0.85)';
			targetCtx.font = 'bold 18px monospace';
			targetCtx.fillText('21:48', 7, 62);
			targetCtx.fillStyle = '#f2f7fa';
			targetCtx.fillText('21:48', 6, 61);
			targetCtx.font = '8px monospace';
			targetCtx.fillStyle = '#38e8c6';
			targetCtx.fillRect(6, 69, 4, 4);
			targetCtx.fillStyle = '#c4d6ee';
			targetCtx.fillText('12-26', 14, 74);
			targetCtx.fillStyle = '#38e8c6';
			targetCtx.fillText('41°C', 49, 74);
		}
	}

	function redraw() { renderBgTo(ctx, state.showClock); }
	redraw();

	canvas.addEventListener('pointerdown', function(ev) {
		if (!state.img) return;
		state.dragging = true;
		state.lastX = ev.clientX;
		state.lastY = ev.clientY;
		canvas.style.cursor = 'grabbing';
		canvas.setPointerCapture(ev.pointerId);
	});
	canvas.addEventListener('pointermove', function(ev) {
		if (!state.dragging) return;
		var rect = canvas.getBoundingClientRect();
		var ratio = rect.width > 0 ? 160 / rect.width : 0.5;
		state.offX += (ev.clientX - state.lastX) * ratio;
		state.offY += (ev.clientY - state.lastY) * ratio;
		state.lastX = ev.clientX;
		state.lastY = ev.clientY;
		redraw();
	});
	canvas.addEventListener('pointerup', function() {
		state.dragging = false;
		canvas.style.cursor = 'grab';
	});

	var fileInput = E('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp,image/gif', style: 'display:none;' });
	fileInput.addEventListener('change', function() {
		var f = fileInput.files && fileInput.files[0];
		if (!f) return;
		var url = URL.createObjectURL(f);
		var im = new Image();
		im.onload = function() {
			URL.revokeObjectURL(url);
			state.img = im;
			state.zoom = 1.0;
			state.offX = 0;
			state.offY = 0;
			zoomInput.value = '100';
			zoomVal.textContent = '100%';
			redraw();
			msgEl.textContent = '已载入图片，可拖动构图后点击上传';
		};
		im.src = url;
	});

	var zoomVal = E('span', { style: 'min-width:38px;display:inline-block;' }, '100%');
	var zoomInput = E('input', { type: 'range', min: '100', max: '300', value: '100', style: 'width:120px;' });
	zoomInput.addEventListener('input', function() {
		state.zoom = Number(zoomInput.value) / 100;
		zoomVal.textContent = zoomInput.value + '%';
		redraw();
	});

	var brightVal = E('span', { style: 'min-width:38px;display:inline-block;' }, '100%');
	var brightInput = E('input', { type: 'range', min: '40', max: '120', value: '100', style: 'width:120px;' });
	brightInput.addEventListener('input', function() {
		state.bright = Number(brightInput.value);
		brightVal.textContent = brightInput.value + '%';
		redraw();
	});

	var pixelSelect = E('select', { style: 'width:auto;min-width:96px;' }, [
		E('option', { value: '1' }, '原图清晰 (1×)'),
		E('option', { value: '2' }, '像素风 (2×)'),
		E('option', { value: '3' }, '粗像素 (3×)')
	]);
	pixelSelect.addEventListener('change', function() {
		state.pixel = Number(pixelSelect.value);
		redraw();
	});

	var vigCheck = E('input', { type: 'checkbox', checked: true });
	vigCheck.addEventListener('change', function() { state.vignette = vigCheck.checked; redraw(); });

	var clkCheck = E('input', { type: 'checkbox', checked: true });
	clkCheck.addEventListener('change', function() { state.showClock = clkCheck.checked; redraw(); });

	var uploadBtn = E('button', {
		type: 'button',
		class: 'btn cbi-button cbi-button-apply',
		click: function() {
			if (!state.img) {
				msgEl.textContent = '请先选择一张图片';
				return;
			}
			renderBgTo(offCtx, false);
			var b64 = encodeCanvasToRgb565B64(offCtx);
			uploadBtn.disabled = true;
			msgEl.textContent = '正在上传 RGB565 (25.6 KB)...';
			callUploadBg(b64).then(function(res) {
				uploadBtn.disabled = false;
				if (res && res.ok) {
					var activeTheme = uci.get('lcd_display', 'main', 'idle_theme') || 'room';
					msgEl.textContent = activeTheme === 'custom'
						? '已上传并热重载生效'
						: '已上传；请点击页面底部「保存并应用」启用自定义底图';
					if (onUploaded) onUploaded();
				} else {
					msgEl.textContent = '上传失败: ' + ((res && res.error) || 'unknown');
				}
			}).catch(function(err) {
				uploadBtn.disabled = false;
				msgEl.textContent = '上传出错: ' + err.message;
			});
		}
	}, '上传并应用');

	var clearBtn = E('button', {
		type: 'button',
		class: 'btn cbi-button cbi-button-reset',
		click: function() {
			callClearBg().then(function() {
				msgEl.textContent = '已清除自定义底图';
				if (onUploaded) onUploaded();
			});
		}
	}, '清除底图');

	return E('div', {
		style: 'padding:10px 12px;border:1px solid rgba(128,128,128,.25);border-radius:8px;' +
			'background:rgba(128,128,128,.05);display:flex;flex-wrap:wrap;gap:14px;align-items:flex-start;'
	}, [
		E('div', {}, [
			canvas,
			E('div', { style: 'font-size:11px;opacity:.7;margin-top:4px;' },
				'在画布上按住拖动调整构图；仅导出 160×80 RGB565 (25.6 KB)')
		]),
		E('div', { style: 'display:flex;flex-direction:column;gap:8px;min-width:220px;flex:1;' }, [
			E('div', { style: 'display:flex;flex-wrap:wrap;gap:6px;align-items:center;' }, [
				fileInput,
				E('button', {
					type: 'button',
					class: 'btn cbi-button',
					click: function() { fileInput.click(); }
				}, '选择图片'),
				uploadBtn,
				clearBtn
			]),
			E('div', { style: 'display:flex;flex-wrap:wrap;gap:12px;align-items:center;font-size:12px;' }, [
				E('label', { style: 'display:flex;align-items:center;gap:6px;' }, ['缩放', zoomInput, zoomVal]),
				E('label', { style: 'display:flex;align-items:center;gap:6px;' }, ['亮度', brightInput, brightVal]),
				E('label', { style: 'display:flex;align-items:center;gap:6px;' }, ['风格', pixelSelect])
			]),
			E('div', { style: 'display:flex;flex-wrap:wrap;gap:14px;align-items:center;font-size:12px;' }, [
				E('label', { style: 'display:flex;align-items:center;gap:5px;cursor:pointer;' }, [vigCheck, '左下角暗角保护时钟']),
				E('label', { style: 'display:flex;align-items:center;gap:5px;cursor:pointer;' }, [clkCheck, '仅预览时钟位置'])
			]),
			E('div', {}, [msgEl])
		])
	]);
}

function addRangeTabOption(section, tab, name, title, desc, min, max, step, defVal, fmt) {
	var o = section.taboption(tab, form.Value, name, title, desc);
	o.datatype = 'range(' + min + ',' + max + ')';
	o.default = String(defVal);
	o.renderWidget = function(section_id, option_index, cfgvalue) {
		var raw = Number(cfgvalue != null ? cfgvalue : this.default);
		if (!isFinite(raw) || raw < min) raw = min;
		if (raw > max) raw = max;
		var val = Math.round((raw - min) / step) * step + min;
		var out = E('span', { style: 'min-width:60px;display:inline-block;font-weight:600;' }, fmt(val));
		var slider = E('input', {
			type: 'range',
			id: 'widget.' + this.cbid(section_id),
			min: String(min),
			max: String(max),
			step: String(step),
			value: String(val),
			style: 'width:180px;vertical-align:middle;'
		});
		slider.addEventListener('input', function() { out.textContent = fmt(Number(slider.value)); });
		return E('div', { style: 'display:flex;align-items:center;gap:10px;' }, [slider, out]);
	};
	o.formvalue = function(section_id) {
		var el = document.getElementById('widget.' + this.cbid(section_id));
		return el ? el.value : null;
	};
	return o;
}

function addCsvSlotOption(section, targetSid, uciOpt, slotIdx, title, choices, defaults) {
	var o = section.option(form.ListValue, uciOpt + '_' + slotIdx, title);
	o.modalonly = true;
	choices.forEach(function(item) { o.value(item[0], item[1]); });
	o.render = function(option_index, section_id, in_modal) {
		if (section_id !== targetSid) return E([]);
		return form.ListValue.prototype.render.call(this, option_index, section_id, in_modal);
	};
	o.cfgvalue = function(section_id) {
		if (section_id !== targetSid) return defaults[slotIdx];
		var raw = uci.get('lcd_display', section_id, uciOpt) || defaults.join(',');
		var parts = raw.split(',');
		return (parts[slotIdx] || defaults[slotIdx] || '').trim();
	};
	o.write = function(section_id, formvalue) {
		if (section_id !== targetSid) return;
		var raw = uci.get('lcd_display', section_id, uciOpt) || defaults.join(',');
		var parts = raw.split(',');
		while (parts.length < defaults.length) parts.push(defaults[parts.length]);
		parts[slotIdx] = formvalue;
		uci.set('lcd_display', section_id, uciOpt, parts.slice(0, defaults.length).join(','));
	};
	o.remove = function() {};
	return o;
}

return view.extend({
	load: function() {
		return Promise.all([
			uci.load('lcd_display'),
			callStatus(true).catch(function() { return {}; }),
			callFrame('').catch(function() { return {}; })
		]);
	},

	render: function(results) {
		var status = results[1] || {};
		var frame = results[2] || {};
		var lastFrameHash = (frame && frame.ok && frame.hash) ? frame.hash : '';
		var brightTimer = null;

		var liveCanvas = E('canvas', {
			width: 160,
			height: 80,
			style: 'width:320px;max-width:100%;height:auto;aspect-ratio:2/1;image-rendering:pixelated;display:block;border-radius:4px;background:#000;'
		});
		var liveCtx = liveCanvas.getContext('2d');
		var badgeEl = E('span', { style: 'font-weight:600;' }, '正在读取小屏状态...');
		var metaEl = E('div', { style: 'font-size:12px;opacity:.8;margin-top:4px;line-height:1.5;' }, '');
		var brightSlider = E('input', {
			type: 'range', min: '1', max: '10',
			value: String(status.backlight_level || uci.get('lcd_display', 'main', 'brightness') || 7),
			style: 'width:150px;vertical-align:middle;'
		});
		var brightText = E('span', { style: 'font-weight:600;min-width:34px;display:inline-block;' },
			brightSlider.value + '/10');
		var pwmNoteEl = E('span', { style: 'font-size:11px;opacity:.75;' }, '');

		function updateStatusUI(st) {
			if (!st) return;
			var stateTxt;
			if (!st.running) stateTxt = '● 服务未运行';
			else if (st.sleeping) stateTxt = '◐ 夜间休眠中' + (st.backlight_level > 0 ? ' (夜灯 1 级)' : ' (已息屏)');
			else if (st.override && st.override_left > 0) stateTxt = '● 实机预览: ' + st.override + ' (' + st.override_left + 's)';
			else stateTxt = '● 运行中 · 当前页: ' + (st.page || 'idle');
			badgeEl.textContent = stateTxt;

			var parts = [];
			if (st.cpu_temp >= 0) parts.push('CPU ' + st.cpu_temp + '°C');
			if (st.nvme_temp >= 0) parts.push('NVMe ' + st.nvme_temp + '°C');
			if (st.fan_label) parts.push('风扇 ' + st.fan_label);
			if (typeof st.rx_mbps === 'number')
				parts.push('↓' + st.rx_mbps.toFixed(1) + ' / ↑' + (st.tx_mbps || 0).toFixed(1) + ' MB/s');
			if (st.wan_ip) parts.push('WAN ' + st.wan_ip);
			metaEl.textContent = parts.join('  ·  ') || '等待守护进程写入实时指标';

			if (st.pwm_dimming === false) {
				brightSlider.disabled = true;
				pwmNoteEl.textContent = '（当前 DTB 仅支持背光开关，刷入新固件后解锁 1-10 级 PWM 调光）';
			} else {
				brightSlider.disabled = false;
				pwmNoteEl.textContent = '（PWM 硬件无频闪调光）';
				if (st.backlight_level >= 1 && st.backlight_level <= 10 && document.activeElement !== brightSlider) {
					brightSlider.value = String(st.backlight_level);
					brightText.textContent = st.backlight_level + '/10';
				}
			}
		}

		function refreshLive() {
			if (document.hidden)
				return Promise.resolve();
			return Promise.all([
				callStatus(false).catch(function() { return null; }),
				callFrame(lastFrameHash).catch(function() { return null; })
			]).then(function(res) {
				if (res[0]) updateStatusUI(res[0]);
				if (res[1] && res[1].ok) {
					if (res[1].hash) lastFrameHash = res[1].hash;
					if (!res[1].unchanged && res[1].data)
						decodeRgb565ToCanvas(liveCtx, res[1].data);
				}
			});
		}

		document.addEventListener('visibilitychange', function onVis() {
			if (!document.body.contains(liveCanvas)) {
				document.removeEventListener('visibilitychange', onVis);
				return;
			}
			if (!document.hidden) refreshLive();
		});

		if (frame && frame.ok && frame.data)
			decodeRgb565ToCanvas(liveCtx, frame.data);
		updateStatusUI(status);

		brightSlider.addEventListener('input', function() {
			var lv = Number(brightSlider.value);
			brightText.textContent = lv + '/10';
			clearTimeout(brightTimer);
			brightTimer = setTimeout(function() {
				callBacklight('level', lv);
			}, 120);
		});

		var previewBtns = PREVIEW_BUTTONS.map(function(item) {
			return E('button', {
				type: 'button',
				class: 'btn cbi-button' + (item[0] === 'auto' ? ' cbi-button-action' : ''),
				style: 'padding:2px 9px;font-size:12px;',
				click: function() {
					callPreview(item[0], 15).then(function() {
						setTimeout(refreshLive, 260);
					});
				}
			}, item[1]);
		});

		var liveCard = E('div', {
			class: 'cbi-section',
			style: 'padding:14px 16px;margin-bottom:14px;display:flex;flex-wrap:wrap;gap:18px;align-items:center;'
		}, [
			E('div', {
				style: 'padding:10px;border-radius:10px;background:#11161d;border:2px solid #26313e;' +
					'box-shadow:0 4px 14px rgba(0,0,0,.22);flex-shrink:0;'
			}, [liveCanvas]),
			E('div', { style: 'flex:1;min-width:260px;display:flex;flex-direction:column;gap:10px;' }, [
				E('div', {}, [badgeEl, metaEl]),
				E('div', { style: 'display:flex;flex-wrap:wrap;gap:8px;align-items:center;font-size:13px;' }, [
					E('span', {}, '实时亮度:'),
					brightSlider,
					brightText,
					E('button', {
						type: 'button', class: 'btn cbi-button', style: 'padding:2px 8px;font-size:12px;',
						click: function() { callBacklight('on', Number(brightSlider.value)).then(function() { setTimeout(refreshLive, 250); }); }
					}, '亮屏'),
					E('button', {
						type: 'button', class: 'btn cbi-button', style: 'padding:2px 8px;font-size:12px;',
						click: function() { callBacklight('off', 0).then(function() { setTimeout(refreshLive, 250); }); }
					}, '息屏'),
					E('button', {
						type: 'button', class: 'btn cbi-button', style: 'padding:2px 8px;font-size:12px;',
						click: function() { callBacklight('auto', 7).then(function() { setTimeout(refreshLive, 250); }); }
					}, '跟随定时'),
					pwmNoteEl
				]),
				E('div', { style: 'display:flex;flex-wrap:wrap;gap:6px;align-items:center;' }, [
					E('span', { style: 'font-size:12px;opacity:.8;margin-right:2px;' }, '15 秒实机预览:'),
				].concat(previewBtns))
			])
		]);

		poll.add(refreshLive, 1.5);

		var m = new form.Map('lcd_display', 'Fine3399 小屏仪表盘',
			'配置 160×80 ST7735S 像素屏的显示策略、配色方案、组件槽位、告警阈值与夜间背光定时；保存并应用后通过 SIGHUP 热重载，不中断实时流量曲线。');

		/* Section 1: Main display configuration (3 clean tabs) */
		var s = m.section(form.NamedSection, 'main', 'display', '显示与全局设置');
		s.addremove = false;
		s.tab('general', '常规与外观');
		s.tab('smart', '触发与数据源');
		s.tab('alerts', '告警与夜间定时');

		var o;
		o = s.taboption('general', form.Flag, 'enabled', '启用小屏显示', '关闭后停止渲染并关闭屏幕背光');
		o.rmempty = false;

		o = s.taboption('general', form.ListValue, 'mode', '显示模式');
		o.value('smart', '智能切换（有流量显示传输，闲时待机并定期插播硬件/网络）');
		o.value('cycle', '自动轮播（按下方页面列表顺序循环）');
		o.value('fixed', '固定页面（始终停留于指定页面，告警仍优先弹出）');
		o.default = 'smart';

		o = s.taboption('general', form.ListValue, 'fixed_page', '固定页面');
		o.depends('mode', 'fixed');
		Object.keys(PAGE_LABELS).forEach(function(k) { o.value(k, PAGE_LABELS[k]); });
		o.default = 'idle';

		o = addRangeTabOption(s, 'general', 'brightness', '默认硬件亮度',
			'PWM0 10 级感知亮度曲线（默认 7 级）', 1, 10, 1, 7,
			function(v) { return v + '/10'; });

		o = s.taboption('general', form.ListValue, 'palette', '系统配色方案', '所有状态页均保持温度三段语义色（<55°C 青绿 / 55-69°C 琥珀 / ≥70°C 珊瑚红）');
		o.value('haruka_ice', '遥·星夜冰蓝 · Haruka Ice（默认）');
		o.value('cyber_mint', '赛博青绿 · Cyber Mint');
		o.value('braun_amber', '博朗琥珀 · Braun Amber');
		o.value('mono_oled', '极简纯黑 · Mono OLED');
		o.default = 'haruka_ice';

		o = s.taboption('general', form.ListValue, 'idle_theme', '待机主题');
		o.value('room', 'Haruka 深夜房间（160×80 全屏像素绘）');
		o.value('desk', 'Haruka 书桌企鹅（像素路由器场景）');
		o.value('minimal', '极简纯黑大时钟');
		o.value('custom', '自定义上传图片');
		o.default = 'room';

		o = s.taboption('general', form.DummyValue, '_custom_bg_editor', '自定义待机图');
		o.depends('idle_theme', 'custom');
		o.rawhtml = true;
		o.renderWidget = function() {
			return buildCustomBgEditor(!!status.custom_bg, function() {
				setTimeout(refreshLive, 300);
			});
		};

		o = s.taboption('general', form.ListValue, 'rate_unit', '网速单位');
		o.value('auto', '自动切换（KB/s ↔ MB/s）');
		o.value('mbs', '固定 MB/s');
		o.value('mbps', '固定 Mbps（超千兆自动 Gb/s）');
		o.default = 'auto';

		o = s.taboption('general', form.ListValue, 'boot_anim', '开机动画');
		o.value('room_fade', 'Haruka 房间渐亮（零额外体积，推荐）');
		o.value('penguin', '像素小企鹅进度条');
		o.value('none', '无开机动画');
		o.default = 'room_fade';

		o = s.taboption('general', form.ListValue, 'transition_style', '切页过渡动画', '仅用于日常切页；严重告警始终 0 ms 瞬切');
		o.value('fade', '柔和淡入淡出 (Fade)');
		o.value('slide', '水平滑动 (Slide)');
		o.value('none', '直接切换');
		o.default = 'fade';

		o = addRangeTabOption(s, 'general', 'transition_ms', '切页过渡时长',
			'拖动调节 200–1000 ms（步进 50 ms，默认 500 ms）', 200, 1000, 50, 500,
			function(v) { return v + ' ms'; });
		o.depends('transition_style', 'fade');
		o.depends('transition_style', 'slide');

		o = s.taboption('general', form.Flag, 'shutdown_frame', '重启 / 升级过渡帧', '关机、重启或 OTA 升级前在小屏定格提示画面');
		o.default = '1';

		/* Tab 2: Smart thresholds & hardware sources */
		o = s.taboption('smart', form.Value, 'active_kb', '进入传输页阈值 (KB/s)', 'WAN 上下行总速率达到此值时自动切至实时流量页');
		o.datatype = 'range(64,512000)';
		o.default = '1024';

		o = s.taboption('smart', form.Value, 'idle_delay', '流量回落延迟 (秒)', '速率持续低于阈值满此秒数后平滑返回待机页');
		o.datatype = 'range(2,120)';
		o.default = '10';

		o = s.taboption('smart', form.Value, 'hw_interval', '待机定期插播间隔 (秒)', '智能模式下每隔此时间依次插播已启用的硬件/网络页；填 0 关闭');
		o.datatype = 'range(0,3600)';
		o.default = '100';

		o = s.taboption('smart', form.ListValue, 'wan_iface', 'WAN 流量统计接口');
		o.value('auto', '自动检测默认路由接口');
		(status.ifaces || []).forEach(function(n) { o.value(n, n); });
		o.default = 'auto';

		o = s.taboption('smart', form.ListValue, 'phy_iface', 'WAN 物理网线口', '用于区分「PPPoE 断线」与「网线拔出」');
		o.value('auto', '自动匹配（PPPoE 默认 eth0）');
		(status.ifaces || []).forEach(function(n) { o.value(n, n); });
		o.default = 'auto';

		o = s.taboption('smart', form.ListValue, 'disk_mount', '主数据盘挂载点', '用于硬件页 SSD 进度条与磁盘满告警');
		o.value('auto', '自动检测 NVMe 分区（回退 /overlay）');
		(status.mounts || []).forEach(function(p) { o.value(p, p); });
		o.default = 'auto';

		/* Tab 3: Alerts & Night Sleep */
		o = s.taboption('alerts', form.Value, 'cpu_hot_limit', 'CPU 高温告警阈值 (°C)', '带 5°C 回差防抖；低于阈值 5°C 自动解除');
		o.datatype = 'range(55,98)';
		o.default = '80';

		o = s.taboption('alerts', form.Value, 'nvme_hot_limit', 'NVMe 高温告警阈值 (°C)', '与 CPU 共用高温告警模板并自动标示 NVMe HOT');
		o.datatype = 'range(50,90)';
		o.default = '70';

		o = s.taboption('alerts', form.Value, 'disk_full_limit', '磁盘空间告警阈值 (%)', 'NVMe 或 /overlay 任一达到阈值即触发；填 0 禁用');
		o.datatype = 'range(0,99)';
		o.default = '90';

		o = s.taboption('alerts', form.DynamicList, 'watch_service', '监控关键服务 (最多 4 个)', '每 10 秒检查 /etc/init.d/<服务> running，连续 2 次未运行弹出告警');
		o.placeholder = '例如 openclash / dockerd / samba4';
		(status.services || []).forEach(function(svc) { o.value(svc, svc); });

		o = s.taboption('alerts', form.Flag, 'sleep_enabled', '启用夜间息屏 / 夜灯定时');
		o.default = '0';

		o = s.taboption('alerts', form.Value, 'sleep_start', '夜间开始时间', '24 小时制 HH:MM，支持跨午夜');
		o.depends('sleep_enabled', '1');
		o.placeholder = '23:00';
		o.default = '23:00';
		o.validate = function(sid, val) {
			return /^([01]\d|2[0-3]):[0-5]\d$/.test(val) ? true : '请输入有效的 24 小时时间（如 23:00）';
		};

		o = s.taboption('alerts', form.Value, 'sleep_end', '夜间结束时间');
		o.depends('sleep_enabled', '1');
		o.placeholder = '07:30';
		o.default = '07:30';
		o.validate = function(sid, val) {
			return /^([01]\d|2[0-3]):[0-5]\d$/.test(val) ? true : '请输入有效的 24 小时时间（如 07:30）';
		};

		o = s.taboption('alerts', form.ListValue, 'sleep_brightness', '夜间显示策略');
		o.depends('sleep_enabled', '1');
		o.value('0', '彻底关闭背光与显存（完全息屏）');
		o.value('1', '超低亮夜灯（PWM 1 级显示待机时钟）');
		o.default = '0';

		o = s.taboption('alerts', form.Flag, 'sleep_wake_alert', '告警时自动唤醒屏幕', '断网、高温、磁盘满或服务异常时临时唤醒并展示告警');
		o.depends('sleep_enabled', '1');
		o.default = '1';

		/* Section 2: Ordered Page Management & Per-Page Component Slots */
		var ps = m.section(form.GridSection, 'page', '页面顺序与组件槽位',
			'拖动或点击排序可调整轮播与定期插播顺序；点击硬件监控页或网络摘要页右侧「编辑」可自定义页面内组件槽位。');
		ps.sortable = true;
		ps.addremove = false;
		ps.nodescriptions = true;
		ps.modaltitle = function(sid) { return '编辑页面: ' + (PAGE_LABELS[sid] || sid); };

		var po;
		po = ps.option(form.DummyValue, '_title', '页面');
		po.modalonly = false;
		po.cfgvalue = function(sid) { return PAGE_LABELS[sid] || sid; };

		po = ps.option(form.Flag, 'enabled', '启用');
		po.editable = true;
		po.rmempty = false;

		po = ps.option(form.Value, 'duration', '停留时长 (秒)');
		po.datatype = 'range(3,120)';
		po.editable = true;
		po.default = '10';

		po = ps.option(form.DummyValue, '_slots_summary', '自定义组件槽位');
		po.modalonly = false;
		po.cfgvalue = function(sid) {
			if (sid === 'hardware') {
				var ts = (uci.get('lcd_display', sid, 'temp_slots') || 'cpu_temp,nvme_temp').split(',');
				var bs = (uci.get('lcd_display', sid, 'bar_slots') || 'cpu,ram,ssd').split(',');
				return '左侧温度: ' + ts.map(function(k) { return optLabel(TEMP_SLOT_OPTS, k.trim()); }).join(' / ') +
					' ｜ 右侧进度条: ' + bs.map(function(k) { return optLabel(BAR_SLOT_OPTS, k.trim()); }).join(' / ');
			}
			if (sid === 'network') {
				var rs = (uci.get('lcd_display', sid, 'rows') || 'wan_ip,today,uptime').split(',');
				return '三行指标: ' + rs.map(function(k) { return optLabel(NET_ROW_OPTS, k.trim()); }).join(' / ');
			}
			return sid === 'idle' ? '时钟 + 温度 + 主题底图' : '下载/上传双 60 秒实时波形';
		};

		/* Hardware 5-slot dropdowns (only shown when editing 'hardware' modal) */
		addCsvSlotOption(ps, 'hardware', 'temp_slots', 0, '左侧上方温度槽位', TEMP_SLOT_OPTS, ['cpu_temp', 'nvme_temp']);
		addCsvSlotOption(ps, 'hardware', 'temp_slots', 1, '左侧下方温度槽位', TEMP_SLOT_OPTS, ['cpu_temp', 'nvme_temp']);
		addCsvSlotOption(ps, 'hardware', 'bar_slots', 0, '右侧第 1 条进度条', BAR_SLOT_OPTS, ['cpu', 'ram', 'ssd']);
		addCsvSlotOption(ps, 'hardware', 'bar_slots', 1, '右侧第 2 条进度条', BAR_SLOT_OPTS, ['cpu', 'ram', 'ssd']);
		addCsvSlotOption(ps, 'hardware', 'bar_slots', 2, '右侧第 3 条进度条', BAR_SLOT_OPTS, ['cpu', 'ram', 'ssd']);

		/* Network 3-row dropdowns (only shown when editing 'network' modal) */
		addCsvSlotOption(ps, 'network', 'rows', 0, '网络摘要第 1 行', NET_ROW_OPTS, ['wan_ip', 'today', 'uptime']);
		addCsvSlotOption(ps, 'network', 'rows', 1, '网络摘要第 2 行', NET_ROW_OPTS, ['wan_ip', 'today', 'uptime']);
		addCsvSlotOption(ps, 'network', 'rows', 2, '网络摘要第 3 行', NET_ROW_OPTS, ['wan_ip', 'today', 'uptime']);

		return m.render().then(function(formEl) {
			return E('div', {}, [liveCard, formEl]);
		});
	}
});
