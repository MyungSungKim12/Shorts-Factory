# Shorts Visual Quality Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans or superpowers:subagent-driven-development. Steps use checkbox syntax.

**Goal:** 사진 반복과 자동 소재 고갈이 공개 업로드로 이어지지 않도록 한다.

**Architecture:** 프로듀서의 실제 소스 기록과 업로드 단계가 같은 검사기를 사용한다. 실패 기록은 서버 복구 폴더에 분리하고, 회차 실행 경로를 보존한다.

**Tech Stack:** Python, FFmpeg, SQLite 읽기, pytest

**Spec:** docs/superpowers/specs/2026-12-03-shorts-visual-quality-design.md

## Task 1: 화면 품질

- [ ] 사진 고정, 같은 두 원본 반복, 충분한 별개 원본, 오래 노출되는 사진을 회귀 테스트한다.
- [ ] 소스 확보 후 TTS·인코딩 전 계획을 검사하고 실제 렌더 로그를 업로드 전에 재검증한다.
- [ ] 충분한 예비 자산·실제 출처·동일한 품질 검사를 확인한다.

## Task 2: 선정과 재시도

- [ ] 서로 다른 지하도시·카타콤, 동일 유적의 표기 차이, 실패 소재 냉각을 회귀 테스트한다.
- [ ] 소재 실패 후 제한된 재선정과 예비 경로를 연결한다. 수동 승인·기존 예약 시각은 유지한다.
- [ ] 전체 테스트, 서버 격리 검증, 커밋·푸시 및 백업 후 배포 상태를 확인한다.
