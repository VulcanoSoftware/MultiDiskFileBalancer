document.addEventListener('DOMContentLoaded', () => {
  // State for dynamic lists
  const srcFolders = ['/media/storage/input'];
  const disks = [
    { name: 'disk1', path: '/media/storage/out1' },
    { name: 'disk2', path: '/media/storage/out2' },
  ];

  // DOM Elements
  const srcFoldersContainer = document.getElementById('srcFoldersContainer');
  const disksContainer = document.getElementById('disksContainer');
  const addSrcFolderBtn = document.getElementById('addSrcFolderBtn');
  const addDiskBtn = document.getElementById('addDiskBtn');
  const yamlOutput = document.getElementById('yamlOutput');
  const copyConfigBtn = document.getElementById('copyConfigBtn');
  const downloadConfigBtn = document.getElementById('downloadConfigBtn');
  const copyStatus = document.getElementById('copyStatus');

  // Input elements
  const inputBackupStrategy = document.getElementById('cfg_backup_strategy');
  const inputRaidSimulation = document.getElementById('cfg_raid_simulation');
  const inputMinFileAge = document.getElementById('cfg_min_file_age_hours');
  const inputScanInterval = document.getElementById('cfg_scan_interval_seconds');
  const inputWebpanelEnabled = document.getElementById('cfg_webpanel_enabled');
  const inputWebpanelPort = document.getElementById('cfg_webpanel_port');
  const inputWebpanelUser = document.getElementById('cfg_webpanel_username');
  const inputWebpanelPass = document.getElementById('cfg_webpanel_password');
  const inputWebdavEnabled = document.getElementById('cfg_webdav_enabled');
  const inputWebdavPort = document.getElementById('cfg_webdav_port');
  const inputSftpEnabled = document.getElementById('cfg_sftp_enabled');
  const inputSftpPort = document.getElementById('cfg_sftp_port');
  const inputWebdavUser = document.getElementById('cfg_webdav_username');
  const inputWebdavPass = document.getElementById('cfg_webdav_password');
  const inputSftpUser = document.getElementById('cfg_sftp_username');
  const inputSftpPass = document.getElementById('cfg_sftp_password');
  const configWarnings = document.getElementById('configWarnings');
  const panelUrl = document.getElementById('panelUrl');
  const panelHint = document.getElementById('panelHint');

  const MIN_PASS_LENGTH = 8;
  const INSECURE_PASS_VALUES = ['changeme', 'admin', 'password'];
  let currentWarnings = [];

  // Single-quoted YAML scalar: safe for '#', ':', quotes and leading symbols.
  const yamlQuote = (v) => `'${String(v).replace(/'/g, "''")}'`;

  function passUsable(value) {
    const v = String(value || '').trim();
    return v.length >= MIN_PASS_LENGTH && !INSECURE_PASS_VALUES.includes(v.toLowerCase());
  }

  // Builds an input with DOM properties, so quotes in values are kept as typed.
  function makeInput(value, placeholder, className, index, ariaLabel) {
    const input = document.createElement('input');
    input.type = 'text';
    input.value = value;
    input.placeholder = placeholder;
    input.className = className;
    input.dataset.index = String(index);
    input.setAttribute('aria-label', ariaLabel);
    return input;
  }

  function makeDeleteButton(className, index, ariaLabel) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = `btn-icon ${className}`;
    btn.dataset.index = String(index);
    btn.setAttribute('aria-label', ariaLabel);
    btn.title = ariaLabel;
    const icon = document.createElement('i');
    icon.className = 'fas fa-trash';
    icon.setAttribute('aria-hidden', 'true');
    btn.appendChild(icon);
    return btn;
  }
  const inputFuseEnabled = document.getElementById('cfg_fuse_enabled');
  const inputFuseMountPoint = document.getElementById('cfg_fuse_mount_point');
  const inputSpaceCheckMinFree = document.getElementById('cfg_space_check_default_min_free_gb');
  const inputAutoCleanupOnMove = document.getElementById('cfg_auto_cleanup_on_move');

  function renderSrcFolders() {
    srcFoldersContainer.replaceChildren();
    srcFolders.forEach((folder, index) => {
      const row = document.createElement('div');
      row.className = 'list-row';
      row.appendChild(makeInput(folder, '/path/to/folder', 'src-input', index, `Input folder ${index + 1}`));
      row.appendChild(makeDeleteButton('delete', index, `Remove input folder ${index + 1}`));
      srcFoldersContainer.appendChild(row);
    });

    srcFoldersContainer.querySelectorAll('.src-input').forEach((input) => {
      input.addEventListener('input', (e) => {
        const idx = parseInt(e.target.dataset.index, 10);
        srcFolders[idx] = e.target.value.trim();
        updateYaml();
      });
    });

    srcFoldersContainer.querySelectorAll('.delete').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        const idx = parseInt(e.currentTarget.dataset.index, 10);
        if (srcFolders.length > 1) {
          srcFolders.splice(idx, 1);
          renderSrcFolders();
          updateYaml();
        }
      });
    });
  }

  function renderDisks() {
    disksContainer.replaceChildren();
    disks.forEach((disk, index) => {
      const row = document.createElement('div');
      row.className = 'list-row disk-row';
      row.appendChild(makeInput(disk.name, `disk${index + 1}`, 'disk-name', index, `Storage disk ${index + 1} name`));
      row.appendChild(makeInput(disk.path, `/media/storage/out${index + 1}`, 'disk-path', index, `Storage disk ${index + 1} path`));
      row.appendChild(makeDeleteButton('delete-disk', index, `Remove storage disk ${index + 1}`));
      disksContainer.appendChild(row);
    });

    disksContainer.querySelectorAll('.disk-name').forEach((input) => {
      input.addEventListener('input', (e) => {
        const idx = parseInt(e.target.dataset.index, 10);
        disks[idx].name = e.target.value.trim();
        updateYaml();
      });
    });

    disksContainer.querySelectorAll('.disk-path').forEach((input) => {
      input.addEventListener('input', (e) => {
        const idx = parseInt(e.target.dataset.index, 10);
        disks[idx].path = e.target.value.trim();
        updateYaml();
      });
    });

    disksContainer.querySelectorAll('.delete-disk').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        const idx = parseInt(e.currentTarget.dataset.index, 10);
        if (disks.length > 1) {
          disks.splice(idx, 1);
          renderDisks();
          updateYaml();
        }
      });
    });
  }

  // Keeps a valid 0 instead of replacing it with the default (parseInt(...) || d would).
  function intOrDefault(raw, fallback) {
    const n = parseInt(raw, 10);
    return Number.isNaN(n) || n < 0 ? fallback : n;
  }

  function generateYaml() {
    const validSrcFolders = srcFolders.filter((f) => f.trim() !== '');
    const validDisks = disks.filter((d) => d.name.trim() !== '' && d.path.trim() !== '');
    const primarySrc = validSrcFolders[0] || '/media/storage/input';
    const lastDisk = validDisks[0] ? validDisks[0].name : 'disk1';

    const backupStrategy = inputBackupStrategy.value;
    const raidSimulation = inputRaidSimulation.value;
    const minFileAgeHours = intOrDefault(inputMinFileAge.value, 4);
    const scanIntervalSeconds = parseInt(inputScanInterval.value, 10) || 120;

    const webpanelEnabled = inputWebpanelEnabled.value === 'true';
    const webpanelPort = parseInt(inputWebpanelPort.value, 10) || 5000;
    const webpanelUser = inputWebpanelUser.value.trim() || 'admin';
    const warnings = [];

    // No default password: if left empty, MultiDisk FileBalancer asks for one on first start.
    let webpanelPass = inputWebpanelPass.value.trim();
    if (webpanelPass && !passUsable(webpanelPass)) {
      warnings.push(`Web panel password must be at least ${MIN_PASS_LENGTH} characters and not a default value. It is left empty, so you are asked for one on first start.`);
      webpanelPass = '';
    }

    // WebDAV and SFTP are only enabled with a password the user chose.
    const webdavUser = inputWebdavUser.value.trim() || 'admin';
    const webdavPass = inputWebdavPass.value.trim();
    let webdavEnabled = inputWebdavEnabled.value === 'true';
    if (webdavEnabled && !passUsable(webdavPass)) {
      warnings.push(`WebDAV stays disabled until you set its own password (at least ${MIN_PASS_LENGTH} characters, not a default value).`);
      webdavEnabled = false;
    }
    const webdavPort = parseInt(inputWebdavPort.value, 10) || 8080;

    const sftpUser = inputSftpUser.value.trim() || 'raiduser';
    const sftpPass = inputSftpPass.value.trim();
    let sftpEnabled = inputSftpEnabled.value === 'true';
    if (sftpEnabled && !passUsable(sftpPass)) {
      warnings.push(`SFTP stays disabled until you set its own password (at least ${MIN_PASS_LENGTH} characters, not a default value).`);
      sftpEnabled = false;
    }
    const sftpPort = parseInt(inputSftpPort.value, 10) || 8081;

    const seenNames = new Set();
    const seenPaths = new Set();
    validDisks.forEach((disk) => {
      const name = disk.name.trim();
      const path = disk.path.trim().replace(/\/+$/, '');
      if (seenNames.has(name)) warnings.push(`Two storage disks are named "${name}". Give every disk its own name.`);
      if (seenPaths.has(path)) warnings.push(`Two storage disks use the path "${disk.path}". Give every disk its own path.`);
      seenNames.add(name);
      seenPaths.add(path);
    });

    const fuseEnabled = inputFuseEnabled.value === 'true';
    const fuseMountPoint = inputFuseMountPoint.value.trim() || '/home/user/Desktop/mount';

    const spaceCheckMinFreeGB = intOrDefault(inputSpaceCheckMinFree.value, 40);
    const autoCleanupOnMove = inputAutoCleanupOnMove.value === 'true';

    let yaml = `# VulcanoCraft MultiDisk FileBalancer config\n`;
    yaml += `# generated via MDFB Config Generator\n\n`;

    yaml += `src: ${yamlQuote(primarySrc)}\n\n`;
    yaml += `src_folders:\n`;
    validSrcFolders.forEach((folder) => {
      yaml += `  - ${yamlQuote(folder)}\n`;
    });

    yaml += `\nwebhook_url: ''\n\n`;

    yaml += `disks:\n`;
    validDisks.forEach((disk) => {
      yaml += `  - name: ${yamlQuote(disk.name)}\n    path: ${yamlQuote(disk.path)}\n`;
    });

    yaml += `\nlast_disk: ${yamlQuote(lastDisk)}\n\n`;

    yaml += `settings:\n`;
    yaml += `  min_file_age_hours: ${minFileAgeHours}\n`;
    yaml += `  extra_safety_space_gb: 5\n`;
    yaml += `  scan_interval_seconds: ${scanIntervalSeconds}\n`;
    yaml += `  console_clear_interval_hours: 6\n`;
    yaml += `  space_check_default_min_free_gb: ${spaceCheckMinFreeGB}\n`;
    yaml += `  backup_strategy: ${backupStrategy}\n`;
    yaml += `  raid_simulation: ${raidSimulation}\n`;
    yaml += `  space_hunter_min_file_age_hours: ${minFileAgeHours}\n`;
    yaml += `  space_hunter_exclude_folders: []\n`;
    yaml += `  space_hunter_dry_run: false\n`;
    yaml += `  space_hunter_max_actions_per_cycle: 0\n`;
    yaml += `  space_hunter_global_fallback: false\n`;
    yaml += `  auto_cleanup_on_move: ${autoCleanupOnMove ? 'true' : 'false'}\n\n`;

    yaml += `space_hunter_disks:\n`;
    validDisks.forEach((disk) => {
      yaml += `  - action: delete\n    min_free_gb: ${spaceCheckMinFreeGB}\n    path: ${yamlQuote(disk.path)}\n    move_destination: null\n`;
    });

    yaml += `\nreverse_raid:\n`;
    yaml += `  enabled: false\n`;
    yaml += `  source_paths:\n`;
    validDisks.forEach((disk) => {
      yaml += `    - ${yamlQuote(disk.path)}\n`;
    });
    yaml += `  destination_path: ${yamlQuote(primarySrc)}\n`;
    yaml += `  min_file_age_hours: 12\n`;
    yaml += `  run_interval_minutes: 10\n\n`;

    yaml += `webdav_server:\n`;
    yaml += `  enabled: ${webdavEnabled ? 'true' : 'false'}\n`;
    yaml += `  host: 0.0.0.0\n`;
    yaml += `  port: ${webdavPort}\n`;
    yaml += `  username: ${yamlQuote(webdavUser)}\n`;
    yaml += `  password: ${yamlQuote(webdavEnabled ? webdavPass : '')}\n`;
    yaml += `  upload_src: ${yamlQuote(primarySrc)}\n`;
    yaml += `  use_fuse_mount_as_root: true\n\n`;

    yaml += `sftp_server:\n`;
    yaml += `  enabled: ${sftpEnabled ? 'true' : 'false'}\n`;
    yaml += `  host: 0.0.0.0\n`;
    yaml += `  port: ${sftpPort}\n`;
    yaml += `  username: ${yamlQuote(sftpUser)}\n`;
    yaml += `  password: ${yamlQuote(sftpEnabled ? sftpPass : '')}\n`;
    yaml += `  upload_src: ${yamlQuote(primarySrc)}\n`;
    yaml += `  use_fuse_mount_as_root: true\n\n`;

    yaml += `nfs_server:\n`;
    yaml += `  enabled: false\n`;
    yaml += `  host: 0.0.0.0\n`;
    yaml += `  port: 2049\n`;
    yaml += `  permitted: '*'\n`;
    yaml += `  upload_src: ${yamlQuote(primarySrc)}\n`;
    yaml += `  use_fuse_mount_as_root: true\n\n`;

    yaml += `fuse_server:\n`;
    yaml += `  enabled: ${fuseEnabled ? 'true' : 'false'}\n`;
    yaml += `  mount_point: ${yamlQuote(fuseMountPoint)}\n`;
    yaml += `  upload_src: ${yamlQuote(primarySrc)}\n\n`;

    yaml += `filebrowser:\n`;
    yaml += `  enabled: false\n`;
    yaml += `  port: 8082\n`;
    yaml += `  state_dir: /var/lib/multidisk-filebalancer/filebrowser\n`;
    yaml += `  username: admin\n`;
    // No password here: Filebrowser asks for one when it is first enabled.
    yaml += `  credentials_initialized: false\n\n`;

    yaml += `webpanel:\n`;
    yaml += `  enabled: ${webpanelEnabled ? 'true' : 'false'}\n`;
    yaml += `  host: 0.0.0.0\n`;
    yaml += `  port: ${webpanelPort}\n`;
    yaml += `  username: ${yamlQuote(webpanelUser)}\n`;
    yaml += `  password: ${yamlQuote(webpanelPass)}\n`;

    currentWarnings = warnings;
    return yaml;
  }

  function hasBlockingWarnings() {
    return currentWarnings.some((w) => w.startsWith('Two storage disks'));
  }

  function updateYaml() {
    yamlOutput.textContent = generateYaml();

    configWarnings.replaceChildren();
    if (currentWarnings.length) {
      const list = document.createElement('ul');
      currentWarnings.forEach((w) => {
        const item = document.createElement('li');
        item.textContent = w;
        list.appendChild(item);
      });
      configWarnings.appendChild(list);
    }
    configWarnings.hidden = currentWarnings.length === 0;

    // Duplicate disks would make a mirror with fewer real copies: block export.
    const blocked = hasBlockingWarnings();
    copyConfigBtn.disabled = blocked;
    downloadConfigBtn.disabled = blocked;

    const panelOn = inputWebpanelEnabled.value === 'true';
    const port = parseInt(inputWebpanelPort.value, 10) || 5000;
    panelUrl.textContent = panelOn ? `http://<your-server-ip>:${port}` : 'Web panel is disabled in step 4.';
    panelHint.textContent = panelOn
      ? 'Sign in with the username & password configured in Step 4 above.'
      : 'Enable the web panel in step 4 to manage MultiDisk FileBalancer from your browser.';
  }

  function nextFreeDisk() {
    const names = new Set(disks.map((d) => d.name.trim()));
    const paths = new Set(disks.map((d) => d.path.trim()));
    let num = disks.length + 1;
    while (names.has(`disk${num}`) || paths.has(`/media/storage/out${num}`)) num += 1;
    return { name: `disk${num}`, path: `/media/storage/out${num}` };
  }

  addSrcFolderBtn.addEventListener('click', () => {
    let num = srcFolders.length + 1;
    while (srcFolders.includes(`/media/storage/input${num}`)) num += 1;
    srcFolders.push(`/media/storage/input${num}`);
    renderSrcFolders();
    updateYaml();
  });

  addDiskBtn.addEventListener('click', () => {
    disks.push(nextFreeDisk());
    renderDisks();
    updateYaml();
  });

  const allInputs = [
    inputBackupStrategy,
    inputRaidSimulation,
    inputMinFileAge,
    inputScanInterval,
    inputWebpanelEnabled,
    inputWebpanelPort,
    inputWebpanelUser,
    inputWebpanelPass,
    inputWebdavEnabled,
    inputWebdavPort,
    inputSftpEnabled,
    inputSftpPort,
    inputWebdavUser,
    inputWebdavPass,
    inputSftpUser,
    inputSftpPass,
    inputFuseEnabled,
    inputFuseMountPoint,
    inputSpaceCheckMinFree,
    inputAutoCleanupOnMove,
  ];

  allInputs.forEach((el) => {
    if (el) {
      el.addEventListener('input', updateYaml);
      el.addEventListener('change', updateYaml);
    }
  });

  copyConfigBtn.addEventListener('click', async () => {
    if (hasBlockingWarnings()) return;
    try {
      await navigator.clipboard.writeText(yamlOutput.textContent);
      copyStatus.textContent = 'Copied config.yml to clipboard!';
      copyStatus.classList.add('active');
      setTimeout(() => {
        copyStatus.classList.remove('active');
      }, 3000);
    } catch (err) {
      copyStatus.textContent = 'Could not copy automatically. Select text above to copy.';
      copyStatus.classList.add('active');
    }
  });

  downloadConfigBtn.addEventListener('click', () => {
    if (hasBlockingWarnings()) return;
    const blob = new Blob([yamlOutput.textContent], { type: 'text/yaml' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'config.yml';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  });

  renderSrcFolders();
  renderDisks();
  updateYaml();
});
