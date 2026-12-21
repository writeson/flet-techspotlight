<!-- One item of the checklist: a check mark and its text. -->
<template>
  <div class="check">
    <svg class="xicon" viewBox="0 0 24 24" aria-hidden="true">
      <path
        d="M5 12.5l4.5 4.5L19 7.5"
        fill="none"
        stroke="currentColor"
        stroke-width="3"
        stroke-linecap="round"
        stroke-linejoin="round"
      />
    </svg>
    <p><slot /></p>
  </div>
</template>
