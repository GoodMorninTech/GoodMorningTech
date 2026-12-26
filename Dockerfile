# Use the official Python image from the Docker Hub
FROM python:3.11-bookworm

# Set the working directory in the container
WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    cron \
    && rm -rf /var/lib/apt/lists/*

# Copy the requirements file to the working directory
COPY requirements.txt requirements.txt

# Install the dependencies
RUN pip install --no-cache-dir -r requirements.txt

# The schedule of the scheduler container
COPY --chmod=0644 crontab /etc/cron.d/goodmorningtech

# Copy the rest of the application code to the working directory
COPY . .

# Expose the port the app runs on
EXPOSE 5000

# Run the command on container startup
# Threads, so one slow page doesn't block the whole website
CMD ["gunicorn", "-b", "0.0.0.0:5000", "--threads", "8", "index:app"]
