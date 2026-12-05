// offline.js
// Handles IndexedDB storage and background syncing for offline functionality

const DB_NAME = 'ExpenseOrbitDB';
const DB_VERSION = 1;
const STORE_NAME = 'offline_expenses';

let db;

// Initialize IndexedDB
const request = indexedDB.open(DB_NAME, DB_VERSION);

request.onerror = (event) => {
    console.error("IndexedDB error:", event.target.error);
};

request.onupgradeneeded = (event) => {
    db = event.target.result;
    if (!db.objectStoreNames.contains(STORE_NAME)) {
        db.createObjectStore(STORE_NAME, { keyPath: 'id', autoIncrement: true });
    }
};

request.onsuccess = (event) => {
    db = event.target.result;
    
    // Attempt to sync immediately on load if online
    if (navigator.onLine) {
        syncOfflineExpenses();
    }
};

// Save expense to IndexedDB when offline
function saveExpenseOffline(expenseData) {
    return new Promise((resolve, reject) => {
        if (!db) {
            reject("Database not initialized");
            return;
        }

        const transaction = db.transaction([STORE_NAME], 'readwrite');
        const store = transaction.objectStore(STORE_NAME);
        
        // Add timestamp for syncing order
        expenseData.timestamp = new Date().toISOString();
        
        const request = store.add(expenseData);
        
        request.onsuccess = () => {
            console.log("Expense saved offline successfully!");
            // Register for background sync if available
            if ('serviceWorker' in navigator && 'SyncManager' in window) {
                navigator.serviceWorker.ready.then(swRegistration => {
                    swRegistration.sync.register('sync-expenses').catch(err => {
                        console.log("Sync registration failed, will rely on online event listener.");
                    });
                });
            }
            resolve();
        };
        
        request.onerror = (err) => {
            console.error("Failed to save offline:", err);
            reject(err);
        };
    });
}

// Read and sync all offline expenses
async function syncOfflineExpenses() {
    if (!db) return;
    
    const transaction = db.transaction([STORE_NAME], 'readonly');
    const store = transaction.objectStore(STORE_NAME);
    const request = store.getAll();
    
    request.onsuccess = async () => {
        const expenses = request.result;
        
        if (expenses.length === 0) return;
        
        console.log(`Attempting to sync ${expenses.length} offline expenses...`);
        
        let syncCount = 0;
        const csrfMeta = document.querySelector('meta[name="csrf-token"]');
        const csrfToken = csrfMeta ? csrfMeta.getAttribute('content') : '';

        for (const exp of expenses) {
            try {
                const headers = {
                    'Content-Type': 'application/json',
                };
                if (csrfToken) {
                    headers['X-CSRFToken'] = csrfToken;
                }

                const response = await fetch('/api/add', {
                    method: 'POST',
                    headers: headers,
                    body: JSON.stringify({
                        amount: exp.amount,
                        category: exp.category,
                        note: exp.note,
                        date: exp.date
                    })
                });
                
                if (response.ok) {
                    const result = await response.json().catch(() => ({}));
                    if (result && result.success) {
                        // Delete from IndexedDB after confirmed backend sync
                        const delTx = db.transaction([STORE_NAME], 'readwrite');
                        delTx.objectStore(STORE_NAME).delete(exp.id);
                        syncCount++;
                    }
                }
            } catch (err) {
                console.error("Sync failed for an item:", err);
            }
        }
        
        if (syncCount > 0) {
            if (window.eoNotify) {
                window.eoNotify(`Synced ${syncCount} offline transaction${syncCount > 1 ? 's' : ''}!`, 'success', 'Back Online');
            }
            const banner = document.getElementById('offline-banner');
            if (banner) {
                banner.style.display = 'none';
            }
        }
    };
}

// Listen for online event to trigger sync automatically
window.addEventListener('online', () => {
    console.log("Back online! Attempting to sync...");
    syncOfflineExpenses();
    
    const banner = document.getElementById('offline-banner');
    if (banner) banner.style.display = 'none';
});

// Show banner when going offline
window.addEventListener('offline', () => {
    console.log("Went offline.");
    const banner = document.getElementById('offline-banner');
    if (banner) {
        banner.style.background = '#e11d48';
        banner.textContent = 'Offline Mode — New expenses will save locally and sync automatically.';
        banner.style.display = 'block';
    }
    if (window.eoNotify) {
        window.eoNotify('You are offline. Expenses will be saved safely on this device.', 'warning', 'Offline Mode');
    }
});
