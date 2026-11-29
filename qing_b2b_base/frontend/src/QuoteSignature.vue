<script setup>
import { ref } from "vue";
import { Button as VanButton } from "vant";

defineProps({ text: Function, busy: Boolean });
const emit = defineEmits(["submit", "close"]);
const name = ref("");
const canvas = ref(null);
const drawn = ref(false);
let pointer = null;

function point(event) {
  const { left, top, width, height } = canvas.value.getBoundingClientRect();
  return [(event.clientX - left) * canvas.value.width / width,
    (event.clientY - top) * canvas.value.height / height];
}
function start(event) {
  if (pointer !== null || event.button !== 0) return;
  pointer = event.pointerId;
  canvas.value.setPointerCapture(pointer);
  const ctx = canvas.value.getContext("2d");
  ctx.strokeStyle = "#17212b";
  ctx.lineWidth = 3;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.beginPath();
  ctx.moveTo(...point(event));
}
function draw(event) {
  if (event.pointerId !== pointer) return;
  const ctx = canvas.value.getContext("2d");
  ctx.lineTo(...point(event));
  ctx.stroke();
  drawn.value = true;
}
function stop(event) {
  if (event.pointerId === pointer) pointer = null;
}
function clear() {
  const pad = canvas.value;
  pad.getContext("2d").clearRect(0, 0, pad.width, pad.height);
  drawn.value = false;
}
function submit() {
  if (!drawn.value || !name.value.trim()) return;
  emit("submit", { name: name.value.trim(), signature: canvas.value.toDataURL().split(",")[1] });
}
</script>

<template>
  <form class="quote-signature" @submit.prevent="submit">
    <label>{{ text("signerName") }}<input v-model="name" maxlength="180" autocomplete="name" required></label>
    <span>{{ text("drawSignature") }}</span>
    <canvas ref="canvas" width="600" height="220" :aria-label="text('drawSignature')"
      @pointerdown="start" @pointermove="draw" @pointerup="stop" @pointercancel="stop" @lostpointercapture="stop"></canvas>
    <div class="inline">
      <van-button type="primary" size="small" native-type="submit" :disabled="!drawn || !name.trim() || busy">
        {{ text("confirmSignature") }}
      </van-button>
      <van-button size="small" :disabled="!drawn || busy" @click="clear">{{ text("clearSignature") }}</van-button>
      <van-button size="small" :disabled="busy" @click="emit('close')">{{ text("cancel") }}</van-button>
    </div>
  </form>
</template>

<style scoped>
.quote-signature { display: grid; gap: .65rem; margin-top: 1rem; }
label { display: grid; gap: .35rem; }
canvas { width: 100%; max-width: 600px; height: auto; border: 1px solid #b8bec6; border-radius: 6px; background: white; touch-action: none; }
</style>
