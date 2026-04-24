# Portal Interno de Parcheo - Guía de instalación

## 1. Instalar Python 3.11+

Descarga e instala Python 3.11 o superior desde el sitio oficial:

- https://www.python.org/downloads/

Durante la instalación en Windows, marca la casilla "Add Python to PATH".

Verifica la instalación:

    python --version


## 2. Crear y activar un entorno virtual (venv)

Desde la raíz del proyecto:

Windows (PowerShell):

    python -m venv .venv
    .\.venv\Scripts\Activate.ps1

Windows (CMD):

    python -m venv .venv
    .venv\Scripts\activate.bat

Linux / macOS:

    python3 -m venv .venv
    source .venv/bin/activate


## 3. Instalar dependencias

Con el venv activo:

    pip install --upgrade pip
    pip install -r requirements.txt

Esto instala:
- PySide6==6.7.1
- schedule==1.2.0
- keyring==24.3.0


## 4. Inicializar la base de datos SQLite

La base de datos se crea automáticamente al arrancar la aplicación. El archivo core/database.py expone la función init_db(), que main.py invoca antes de mostrar la ventana principal. Se creará un archivo patching_portal.db en la raíz del proyecto con todas las tablas necesarias.

Si deseas inicializarla manualmente (por ejemplo, para verificar el esquema):

    python -c "from core.database import init_db; init_db(); print('DB inicializada.')"


## 5. Ejecutar la aplicación

Con el venv activo y desde la raíz del proyecto:

    python main.py

Se abrirá la ventana principal con las pestañas: Credenciales, vCenter, Servers, Mantenimiento, KB Repository, Jobs, Logs.


## 6. Empaquetado con PyInstaller (opcional)

Para generar un ejecutable standalone para Windows:

    pip install pyinstaller
    pyinstaller --onefile --windowed main.py

El ejecutable quedará en la carpeta dist/. Notas:

- Si agregas recursos (iconos, imágenes), inclúyelos con --add-data.
- Para que keyring funcione correctamente tras el empaquetado, puede ser necesario agregar --collect-all keyring.
- El archivo patching_portal.db se creará junto al .exe la primera vez que lo ejecutes.