# Imagen base ligera de Python
FROM python:3.11-alpine

# Establecer el directorio de trabajo
WORKDIR /app

# Instalar dependencias del sistema necesarias para compilar librerías como lxml
RUN apk add --no-cache gcc musl-dev libxslt-dev libxml2-dev

# Copiar el archivo de requerimientos y las dependencias
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copiar el resto del código (incluyendo app/ y templates/)
COPY . .

# Crear el directorio para guardar el estado si no existe
RUN mkdir -p data

# Exponer el puerto en el que correrá FastAPI
EXPOSE 8000

# Comando para iniciar la aplicación
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]