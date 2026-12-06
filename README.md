# ToneAtlas

Web app to find songs and save the guitar tone of each one: a chain of pedals plus an amp, with all its knobs. It includes a local AI assistant that suggests the settings.

Individual project for the course **Advanced Software Development for the Web of Data** (Desarrollo Avanzado de Software para la Web de Datos, University of Deusto).

- **`src/`**: source code of the 4 microservices (Python/FastAPI and Node.js/Express), Docker Compose and the [README with setup instructions](src/README.md).
- **`presentation/`**: final presentation.

Quick start (with Docker Desktop):

```bash
cd src
docker compose up --build -d
```

Web app: http://localhost:8080 · API: http://localhost:8080/docs
