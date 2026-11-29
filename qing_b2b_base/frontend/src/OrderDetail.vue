<script setup>
import { ref } from "vue";
import { Button as VanButton } from "vant";
import QuoteSignature from "./QuoteSignature.vue";

defineProps({ order: Object, text: Function, money: Function, busy: Boolean });
const emit = defineEmits(["repeat", "download", "cancel", "sign"]);
const signing = ref(false);
const cancelling = ref(false);
</script>

<template>
  <div class="order-detail">
    <ul class="slip-lines">
      <li v-for="(line, index) in order.lines" :key="index">
        <div>{{ line.name }}<small>{{ line.quantity }} × {{ line.unit_name }}<span v-if="line.delivered !== undefined" class="shipped">{{ text("shippedQty") }} {{ line.delivered }}</span></small></div>
        <strong class="num">{{ money(line.total, order.currency) }}</strong>
      </li>
    </ul>
    <div class="inline">
      <van-button type="primary" size="small" @click="emit('repeat')">{{ text("refill") }}</van-button>
      <van-button size="small" @click="emit('download')">{{ text("pdf") }}</van-button>
      <van-button v-if="order.can_sign" size="small" :disabled="busy" @click="signing = !signing; cancelling = false">{{ text("signQuote") }}</van-button>
      <van-button v-if="order.can_cancel" size="small" :disabled="busy" @click="cancelling = !cancelling; signing = false">{{ text("cancelQuote") }}</van-button>
    </div>
    <quote-signature v-if="order.can_sign && signing" :text="text" :busy="busy"
      @submit="emit('sign', $event)" @close="signing = false" />
    <div v-if="order.can_cancel && cancelling" class="quote-confirm">
      <p>{{ text("cancelQuotePrompt") }}</p>
      <div class="inline">
        <van-button type="danger" size="small" :disabled="busy" @click="emit('cancel')">{{ text("cancelQuote") }}</van-button>
        <van-button size="small" :disabled="busy" @click="cancelling = false">{{ text("keepQuote") }}</van-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.quote-confirm { margin-top: 1rem; }
.inline { flex-wrap: wrap; }
</style>
