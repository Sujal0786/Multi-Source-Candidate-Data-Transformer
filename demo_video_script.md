# 🎥 Demo Video Script — Multi-Source Candidate Data Transformer

**Length**: ~2 minutes (120 seconds)  
**Goal**: Demonstrate correctness, determinism, robust error handling, and runtime output configuration.

---

## ⏱️ Script Breakdown

### 1. Introduction (0:00 - 0:10)
> *"Hello! I'm showcasing the Multi-Source Candidate Data Transformer built for the Eightfold AI Engineering Intern Assignment. This is a deterministic, explainable data ingestion pipeline written in clean Python with zero non-standard runtime dependencies."*

### 2. Show Input Dataset (0:10 - 0:25)
> *"Our project processes candidate records across multiple structured and unstructured sources. We have structured data in `sample-data/recruiter.csv` and `sample-data/ats.json`, unstructured developer data in a GitHub usernames text file with local offline profile caches, and free-text notes in `sample-data/recruiter_notes.txt`."*

### 3. Run Pipeline with Default Config (0:25 - 0:45)
> *"Let's run the pipeline. I'll execute the CLI tool using our default full schema configuration. You'll see structured logs detailing each of our 7 pipeline stages, including detecting types, adapting schemas, E.164 phone formatting, and matching identities."*
> 
> *[Action: Run command in terminal]*
> `python -m src.cli --input sample-data --config configs/default.json --output output/default-profile.json`

### 4. Show Default output JSON (0:45 - 1:00)
> *"The output has been written. Opening `output/default-profile.json`, we see a clean Canonical Profile format. Notice the E.164 phone numbers, ISO-3166-1 alpha-2 country codes, canonical lowercase skill lists, and complete audit provenance detailing the origins of every single value."*

### 5. Run Custom Config Projection (1:00 - 1:15)
> *"Downstream services often require custom schemas. Without editing any Python code, we can reshape the output at runtime using a config JSON. Let's run it with `configs/custom.json`."*
> 
> *[Action: Run command in terminal]*
> `python -m src.cli --input sample-data --config configs/custom.json --output output/custom-profile.json`

### 6. Show Reshaped output JSON (1:15 - 1:30)
> *"Opening `output/custom-profile.json`, you see the output has been completely restructured: nested values like `location.city` are resolved to the root, keys are renamed, and we've toggled off provenance to optimize payload size."*

### 7. Graceful Error Handling (1:30 - 1:45)
> *"The system is exceptionally fault-tolerant. Let's run it with a directory containing corrupted JSON, unsupported extensions, and empty CSVs inside the `sample-data/malformed/` folder. The system outputs warnings, degrades gracefully, and successfully processes valid records instead of crashing."*

### 8. Run Unit Tests (1:45 - 1:55)
> *"To ensure long-term stability and regression safety, I have built a test suite with 88 tests covering extraction, normalizations, merging, and missing policies."*
> 
> *[Action: Run command]*
> `pytest`

### 9. Conclusion (1:55 - 2:00)
> *"I decoupled the internal Canonical Profile model from the runtime Projection Layer, ensuring a deterministic, explainable, and highly configurable integration engine. Thank you!"*
