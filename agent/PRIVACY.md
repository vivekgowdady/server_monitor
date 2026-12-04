# InfraPulse Agent: Privacy Policy

The InfraPulse Agent is installed by your organisation's IT team to monitor the
health of this computer. This notice explains what it does and does not do.

## What the agent collects

- **Computer details:** computer name, hostname, operating system and version,
  public IP address, uptime and boot time.
- **Performance:** CPU, memory and swap usage; disk usage per drive and
  read/write activity; network traffic totals; CPU temperature and frequency;
  GPU load, memory, temperature and power where available.
- **Running programs:** the names, process IDs, status and CPU/memory use of
  the busiest processes, and the names and status of PM2 applications.
- **Hardware and security settings** (a few times a day): manufacturer, model
  and serial number, CPU, memory and disk models and sizes, whether it is a
  virtual machine, which network ports are open and by which program, firewall
  and antivirus status, SSH login settings, pending updates and reboots, and
  the number of failed SSH logins.
- **Containers and services:** names and state of Docker containers and
  system services (read-only).
- **Warning and error log messages:** from the system log (journald or
  syslog on Linux, the System and Application Event Logs on Windows), PM2
  error logs, and any log files your administrator lists. Only entries at
  warning level or worse are sent. Your administrator can turn this off
  (`INFRAPULSE_LOGS=0`).

## What the agent never collects

- The contents of your files, documents, emails or messages (other than the
  log messages described above).
- Keystrokes, screenshots, camera, microphone or clipboard contents.
- Passwords, browser history, cookies or website contents.
- Command-line arguments, environment variables or other secrets of programs.

## Where the data goes

Data is sent only to the InfraPulse server your organisation set up (the
"Server address" entered during installation), every few seconds as
configured. It is not sent to the makers of InfraPulse or to any third party.
Use HTTPS for the server address so data is encrypted in transit.

## How long it is kept

The InfraPulse server keeps performance data for the retention period your
administrator configures (7 days by default), then deletes it automatically.

## Who can see it

Only people your administrator gives access to this computer in InfraPulse.

## Your control

The agent can be removed at any time: on Windows with **Uninstall** in the
InfraPulse Agent app, on Linux with the installer's `--uninstall` option.
Questions about this monitoring should go to your IT administrator.
