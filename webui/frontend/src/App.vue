<script setup>
import vi from 'element-plus/es/locale/lang/vi'
import AdminLayout from '@/layouts/AdminLayout.vue'
</script>

<template>
  <el-config-provider :locale="vi">
    <AdminLayout />
  </el-config-provider>
</template>
