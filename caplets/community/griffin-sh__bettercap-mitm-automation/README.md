# Bettercap MITM Automation Script

An automated network configuration script (Caplet) for **Bettercap** designed to streamline local network vulnerability assessments, Layer-2 ARP spoofing defenses, and traffic analysis.

---

## 🚀 Features
* **Automated Discovery:** Instantly starts passive and active host discovery on the subnet upon initialization.
* **Full-Duplex Spoofing:** Automates bidirectional ARP poisoning to ensure complete traffic routing control between the target and the gateway.
* **Streamlined Packet Sniffing:** Automatically activates network sniffing to monitor packet headers, broadcasts (mDNS/ZeroConf), and plain-text HTTP data streams.

---

## 🛠️ Requirements & Lab Setup
* **OS:** Kali Linux or any Linux distribution with `bettercap` installed.
* **Environment:** Executed strictly within a dedicated, physically isolated sandbox network containing explicitly owned test hardware.

---

## 📖 How to Use

1. Clone or download your custom `.cap` file to your Kali Linux machine.
2. Open a terminal in the directory where the file is saved.
3. Edit the script to ensure your specific target IP is set under `arp.spoof.targets`.
4. Run Bettercap and load the caplet using the following command:

```bash
sudo bettercap -iface [your_network_interface] -caplet your_script_name.cap
