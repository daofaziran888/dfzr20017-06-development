<template>
  <div class="app-shell">
    <aside class="app-side">
      <h1 class="app-title">非遗文化传承保护平台</h1>
      <nav class="nav-list">
        <RouterLink v-for="item in navItems" :key="item.path" :to="item.path" class="nav-item">
          {{ item.label }}
        </RouterLink>
      </nav>
    </aside>
    <main class="app-main">
      <header class="app-head">
        <span class="head-desc">非遗传承人、保护单位和专家协作管理非遗项目申报、传承人认定、技艺记录、文化活动组织和濒危等级评估，确保每项非遗技艺得到系统性记录与活态传承。</span>
      </header>
      <RouterView :key="$route.path" />
    </main>
  </div>
</template>

<script setup lang="ts">
const navItems = [{ label: "运营概览", path: "/" }, { label: "非遗项目", path: "/heritage_item" }, { label: "传承人名录", path: "/inheritor" }, { label: "技艺实录", path: "/skill_record" }, { label: "传习所", path: "/workshop" }, { label: "授徒记录", path: "/training" }, { label: "展演活动", path: "/exhibition" }, { label: "田野调查", path: "/survey" }, { label: "濒危评估", path: "/endangerment" }, { label: "专项经费", path: "/funding" }, { label: "经费额度管控", path: "/fund-control" }, { label: "专家评审", path: "/audit" }, { label: "文献档案", path: "/documentation" }, { label: "修复保护", path: "/restoration" }, { label: "文创开发", path: "/product_dev" }, { label: "民俗节庆", path: "/festival" }, { label: "数字档案", path: "/digital_archive" }, { label: "合作交流", path: "/cooperation" }, { label: "知识产权", path: "/rights" }, { label: "年度报告", path: "/annual_report" }]
</script>
