<script setup lang="ts">
// @ts-nocheck
import { ref, reactive, watch } from "vue";
import { useI18n } from "vue-i18n";
import { ElMessage } from "element-plus";
import { Icon } from "@iconify/vue";
import axios from "axios";
import { apiBaseUrl } from "@/config/api";

const props = defineProps<{
  modelValue: boolean;
  accountId: string;
  currentDisplayUrl: string | null;
}>();
const emit = defineEmits(["update:modelValue", "bound"]);

const { t: $t } = useI18n();
const proxyForm = reactive({ proxy_url: "" });
const testing = ref(false);
const saving = ref(false);
const testResult = ref(null as any);

watch(
  () => props.modelValue,
  (visible) => {
    if (visible) {
      proxyForm.proxy_url = "";
      testResult.value = null;
    }
  },
);

const close = () => emit("update:modelValue", false);

const testConnection = async () => {
  if (!proxyForm.proxy_url.trim()) {
    ElMessage.warning($t("views.cookiemanager.proxy.urlRequired"));
    return;
  }
  testing.value = true;
  testResult.value = null;
  try {
    const response = await axios.post(
      `${apiBaseUrl}/admin/cookie/proxy-binding/test`,
      { account_id: props.accountId, proxy_url: proxyForm.proxy_url.trim() },
    );
    if (response.data.code === 10000) {
      testResult.value = response.data.data;
    } else {
      ElMessage.error(response.data.msg);
    }
  } catch (error) {
    ElMessage.error($t("views.cookiemanager.proxy.testFailed"));
  } finally {
    testing.value = false;
  }
};

const saveBinding = async () => {
  if (!proxyForm.proxy_url.trim()) {
    ElMessage.warning($t("views.cookiemanager.proxy.urlRequired"));
    return;
  }
  saving.value = true;
  try {
    const response = await axios.put(
      `${apiBaseUrl}/admin/cookie/proxy-binding/${encodeURIComponent(props.accountId)}`,
      { proxy_url: proxyForm.proxy_url.trim() },
    );
    if (response.data.code === 10000) {
      ElMessage.success($t("views.cookiemanager.proxy.bound"));
      emit("bound");
      close();
    } else {
      ElMessage.error(response.data.msg);
    }
  } catch (error) {
    ElMessage.error($t("views.cookiemanager.proxy.saveFailed"));
  } finally {
    saving.value = false;
  }
};
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    :title="$t('views.cookiemanager.proxy.bindTitle')"
    width="520px"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <el-form label-width="110px">
      <el-form-item :label="$t('views.cookiemanager.proxy.accountLabel')">
        <el-input :model-value="accountId" disabled />
      </el-form-item>
      <el-form-item :label="$t('views.cookiemanager.proxy.urlLabel')">
        <el-input
          v-model="proxyForm.proxy_url"
          :placeholder="$t('views.cookiemanager.proxy.urlPlaceholder')"
          clearable
        />
      </el-form-item>
      <el-form-item
        v-if="currentDisplayUrl"
        :label="$t('views.cookiemanager.proxy.currentLabel')"
      >
        <span class="current-proxy">{{ currentDisplayUrl }}</span>
      </el-form-item>
    </el-form>
    <el-alert
      v-if="testResult"
      :type="testResult.success ? 'success' : 'error'"
      :closable="false"
      class="test-result"
    >
      <template #title>
        <span v-if="testResult.success">{{
          $t("views.cookiemanager.proxy.testOk", { ms: testResult.elapsed_ms })
        }}</span>
        <span v-else>{{
          $t("views.cookiemanager.proxy.testError", {
            error: testResult.error || "",
          })
        }}</span>
      </template>
      <div class="test-url">{{ testResult.display_url }}</div>
    </el-alert>
    <template #footer>
      <el-button @click="close">{{
        $t("views.cookiemanager.proxy.cancel")
      }}</el-button>
      <el-button :loading="testing" @click="testConnection">
        <Icon icon="mdi:connection" />&nbsp;{{
          $t("views.cookiemanager.proxy.test")
        }}</el-button
      >
      <el-button type="primary" :loading="saving" @click="saveBinding">
        <Icon icon="mdi:lan-connect" />&nbsp;{{
          $t("views.cookiemanager.proxy.save")
        }}</el-button
      >
    </template>
  </el-dialog>
</template>

<style scoped>
.current-proxy {
  font-family: monospace;
  color: var(--el-text-color-secondary);
  word-break: break-all;
}
.test-result {
  margin-top: 8px;
}
.test-url {
  font-family: monospace;
  font-size: 12px;
  word-break: break-all;
}
</style>
