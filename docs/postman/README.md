# Postman Collection & QA Testing Guide

This directory contains the Postman workspace artifacts (collection, environments, globals, and OpenAPI spec) for testing the **Scholarly Journal Publishing & Peer-Review Management Backend**.

## Prerequisites

1. Start the local backend server and seed the demo data (see root `README.md`):
   ```bash
   alembic upgrade head
   python -m scripts.seed_demo
   uvicorn app.main:app --reload
   