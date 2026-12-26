<script setup lang="ts">
import { computed } from 'vue'
import { useSlideContext } from '@slidev/client'

// Rendered on every slide: the page number, bottom right. Slides whose
// class includes `art` or `nonum` go without; `dark` slides get the light
// color.
const { $page, $frontmatter, $nav } = useSlideContext()
const classes = computed(() => String($frontmatter.class ?? '').split(/\s+/))
</script>

<template>
  <div
    v-if="!classes.includes('art') && !classes.includes('nonum')"
    class="pagenum"
    :class="{ 'on-dark': classes.includes('dark') }"
  >
    {{ $page }} / {{ $nav.total }}
  </div>
</template>
