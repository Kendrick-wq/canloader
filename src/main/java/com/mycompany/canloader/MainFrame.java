//package com.mycompany.canloader;
//
//import javax.swing.*;
//import javax.swing.table.DefaultTableModel;
//import java.awt.*;
//import java.io.File;
//
//public class MainFrame extends JFrame {
//    // Swing 组件声明
//    private JProgressBar progressBar;
//    private JButton startButton;
//    private JButton resetButton;
//    private JButton openCanButton;
//    private JButton exitForwardButton;
//    private JButton button_OneClickUpgrade;
//    private JButton clearDevicesButton;
//    private JButton exitLoadButton;
//    private JButton enterLoadButton;
//    private JTable deviceTable;
//    public DefaultTableModel tableModel;
//    private JLabel statusLabel;
//    private JTextField sectionField;
//    private JButton forwardButton;
//    private JLabel text_CANSTATE;
//    private CanTaskThread canTaskThread;
//
//
//
//      public static final class Messages {
//        static final String FLASH_FAIL = "烧录失败，请检查设备连接";
//        static final String FLASH_SUCCESS = "烧录成功完成";
//        static final String UNKNOWN_ERROR = "发生未知错误，请联系技术支持";
//        static final String OPERATION_CANCEL = "操作已取消";
//        static final String INTERRUPTED = "烧录被中断！";
//    }
//
//    // 常量定义
//    private static final int FRAME_WIDTH = 800;
//    private static final int FRAME_HEIGHT = 600;
//    
//
//    public MainFrame() {
//        initializeUI();
//        canTaskThread = new CanTaskThread(this);
//        canTaskThread.start(); // ✅ 启动后台线程，确保 sendQueue 有效
//        ParamRow defaultParam = new ParamRow();
//        OUtils.setCurrentParam(defaultParam);
//
//    }
//
//    private void initializeUI() {
//    // 1. 基础窗口设置
//    setTitle("CAN 程序烧录工具");
//    setSize(FRAME_WIDTH, FRAME_HEIGHT);
//    setDefaultCloseOperation(JFrame.EXIT_ON_CLOSE);
//    setLayout(new BorderLayout(10, 10));
//    setExtendedState(JFrame.MAXIMIZED_BOTH);
//
//    // 2. 创建顶部控制面板
//    JPanel controlPanel = new JPanel(new FlowLayout(FlowLayout.LEFT, 10, 10));
//
//    openCanButton = new JButton("打开CAN");
//    openCanButton.setEnabled(true);
//    openCanButton.addActionListener(e -> handleOpenCanClick());
//    controlPanel.add(openCanButton);
//
//    JButton openFileButton = new JButton("打开升级文件");
//    sectionField = new JTextField(5);
//    sectionField.setEditable(false);
//    openFileButton.addActionListener(e -> OpenCanLoaderFile());
//    controlPanel.add(openFileButton);
//    controlPanel.add(new JLabel("段数:"));
//    controlPanel.add(sectionField);
//
//    forwardButton = new JButton("进入转发");
//    forwardButton.setEnabled(true);
//    forwardButton.addActionListener(e -> handleEnterForward());
//    controlPanel.add(forwardButton);
//
//    exitForwardButton = new JButton("退出转发");
//    exitForwardButton.addActionListener(e -> handleExitForward());
//    controlPanel.add(exitForwardButton);
//
//    enterLoadButton = new JButton("进入烧录模式");
//    enterLoadButton.addActionListener(e -> handleEnterLoadMode());
//    controlPanel.add(enterLoadButton);
//
//    exitLoadButton = new JButton("退出烧录");
//    exitLoadButton.addActionListener(e -> handleExitLoadClick());
//    controlPanel.add(exitLoadButton);
//
//    startButton = new JButton("开始烧录");
//    resetButton = new JButton("重置");
//    resetButton.setEnabled(false);
//    startButton.addActionListener(e -> handleStartLoadClick());
//    resetButton.addActionListener(e -> resetDeviceTable());
//    controlPanel.add(startButton);
//    controlPanel.add(resetButton);
//
//    clearDevicesButton = new JButton("清除设备");
//    clearDevicesButton.addActionListener(e -> RemoveAllDevice());
//    controlPanel.add(clearDevicesButton);
//    
//    button_OneClickUpgrade = new JButton("一键升级");
//    button_OneClickUpgrade.addActionListener(e -> {
//    OneClickUpgrade task = new OneClickUpgrade(this);
//    new Thread(task).start();
//});
//    controlPanel.add(button_OneClickUpgrade);
//
//    // 3. 创建设备表格
//    String[] columns = {"序号", "网络号", "ECU号", "Boot版本", "程序版本", "运行模式", "状态", "ECU类型", "CAN口"};
//    tableModel = new DefaultTableModel(columns, 0);
//    deviceTable = new JTable(tableModel);
//    JScrollPane scrollPane = new JScrollPane(deviceTable);
//
//    // 4. 创建底部面板（包含进度条和状态栏）
//    JPanel bottomPanel = new JPanel(new BorderLayout());
//
//    // 4.1 创建进度条面板
//    JPanel progressPanel = new JPanel(new BorderLayout());
//    progressBar = new JProgressBar(0, 100);
//    progressBar.setStringPainted(true);
//    progressPanel.setBorder(BorderFactory.createTitledBorder("烧录进度"));
//    progressPanel.add(progressBar, BorderLayout.CENTER);
//
//    // 4.2 创建状态栏面板
//    JPanel statusPanel = new JPanel(new BorderLayout());
//    statusPanel.setBorder(BorderFactory.createEtchedBorder());
//    text_CANSTATE = new JLabel("未连接");
//    statusLabel = new JLabel("状态信息");
//    statusPanel.add(statusLabel, BorderLayout.WEST);
//    statusPanel.add(text_CANSTATE, BorderLayout.EAST);
//
//    // 4.3 组合进度条和状态栏
//    bottomPanel.add(progressPanel, BorderLayout.CENTER);
//    bottomPanel.add(statusPanel, BorderLayout.SOUTH);
//
//    // 5. 组装整体布局
//    add(controlPanel, BorderLayout.NORTH);
//    add(scrollPane, BorderLayout.CENTER);
//    add(bottomPanel, BorderLayout.SOUTH);
//
//    setVisible(true);
//}
//
//
//
//    // 更新进度（线程安全）
//    public void updateLoadingState(int section, int retries, int time, int progress) {
//        SwingUtilities.invokeLater(() -> {
//            progressBar.setValue(progress);
//            statusLabel.setText(String.format(
//                "正在烧录第 %d 段 | 重试次数: %d | 已用时间: %d秒", 
//                section, retries, time
//            ));
//        });
//    }
//
//        public static void showMessageBox(String messageKey, MessageType type) {
//        String message;
//        switch(messageKey) {
//            case "device[6]y7": 
//                message = Messages.FLASH_FAIL;
//                break;
//            case "device[6]y8": 
//                message = Messages.FLASH_SUCCESS;
//                break;
//            case "device[6]y11": 
//                message = Messages.UNKNOWN_ERROR;
//                break;
//            default:
//                message = Messages.UNKNOWN_ERROR;
//        }
//          int messageType = (type == MessageType.SUCCESS) ? 
//            JOptionPane.INFORMATION_MESSAGE : JOptionPane.ERROR_MESSAGE;
//        
//        JOptionPane.showMessageDialog(null, message, "系统消息", messageType);
//    }
//
//    // 重置设备表格
//    private void resetDeviceTable() {
//        tableModel.setRowCount(0);
//        progressBar.setValue(0);
//        statusLabel.setText("已重置");
//        startButton.setEnabled(true);
//        resetButton.setEnabled(false);
//    }
//     
//    public void OpenCanLoaderFile() {
//    String path = "/ssd/ota/OTA_File/otafile/S3G_BCMU_Release.hex";
//
//    File file = new File(path);
//    if (!file.exists()) {
//        System.err.println("文件不存在: " + path);
//        sectionField.setText("0");
//        statusLabel.setText("文件不存在: " + path);
//        return;
//    }
//
//    int bufferSize = 1024; // 默认 1024 字节
//    Cost.FLASH_DATA_BUF_SIZE = bufferSize;
//    Cost.FLASH_DATA_BUF_LENGTH = bufferSize;
//
//    UserExplainFile parser = new UserExplainFile(bufferSize);
//    if (parser.ReadFile(path) == 0) {
//        int sectionNum = UserExplainFile.Flash_SectionNum;
//        sectionField.setText(Integer.toString(sectionNum));
//        statusLabel.setText("文件解析成功：" + path);
//    } else {
//        System.err.println("文件解析失败，请检查文件格式: " + path);
//        sectionField.setText("0");
//        statusLabel.setText("文件解析失败: " + path);
//    }
//}
//
//
//    private void handleEnterForward() {
//    int selectedRow = deviceTable.getSelectedRow();
//    if (selectedRow < 0 && tableModel.getRowCount() == 1) {
//        selectedRow = 0; // 默认选中唯一设备
//    }
//
//    if (selectedRow < 0) {
//        JOptionPane.showMessageDialog(this, "未选择任何设备", "提示", JOptionPane.WARNING_MESSAGE);
//        return;
//    }
//
//    String netStr = tableModel.getValueAt(selectedRow, 1).toString().trim();
//    String ecuStr = tableModel.getValueAt(selectedRow, 2).toString().trim();
//
//    try {
//        int net = Integer.parseInt(netStr);
//        int ecu = Integer.parseInt(ecuStr);
//
//        // 可以在这里弹出你自己的配置窗口，也可以直接设置参数
//        // 这里只是示例弹出一个简单对话框
//        //ForwardConfigDialog dialog = new ForwardConfigDialog(this, net, ecu);
//        //dialog.setVisible(true);
//
//        // 模拟进入转发命令
//        UserCanMsgApi.Can_IntoTranSmitCmd(net, ecu);
//        JOptionPane.showMessageDialog(this, "已进入转发命令", "成功", JOptionPane.INFORMATION_MESSAGE);
//
//    } catch (NumberFormatException ex) {
//        JOptionPane.showMessageDialog(this, "设备号或网络号格式错误", "错误", JOptionPane.ERROR_MESSAGE);
//    }
//}
//    
//    private void handleExitForward() {
//    if (!CanTaskThread.IsWorking()) {
//        JOptionPane.showMessageDialog(this, "CAN设备未打开，请先打开CAN设备", "提示", JOptionPane.WARNING_MESSAGE);
//        return;
//    }
//
//    if (UserLoadFlash.PCWorkState == 1) {
//        JOptionPane.showMessageDialog(this, "正在烧录中，无法退出转发！", "提示", JOptionPane.WARNING_MESSAGE);
//        return;
//    }
//
//    RemoveAllDevice(); // 清空表格和记录
//    UserCanMsgApi.Can_OutOfTranSmitCmd(0xff, 0xff);
//    JOptionPane.showMessageDialog(this, "已发送退出转发命令", "信息", JOptionPane.INFORMATION_MESSAGE);
//}
//    
//    private void handleEnterLoadMode() {
//    int selectedRow = deviceTable.getSelectedRow();
//    if (selectedRow < 0 && tableModel.getRowCount() == 1) {
//        selectedRow = 0; // 默认选中唯一设备
//    }
//    String netStr = tableModel.getValueAt(selectedRow, 1).toString().trim();
//    String ecuStr = tableModel.getValueAt(selectedRow, 2).toString().trim();
//    int netsrc = Integer.parseInt(netStr);
//    int ecusrc = Integer.parseInt(ecuStr);
//    UserLoadFlash.UpdataLoadNet(netsrc, ecusrc);
//   
//    int net = UserLoadFlash.LoadNet;
//    int ecu = UserLoadFlash.LoadEcu;
//    boolean isExist = false;
//
//    // 检查设备表中是否包含该设备
//    for (int k = 0; k < tableModel.getRowCount(); k++) {
//        int curNet = Integer.parseInt(tableModel.getValueAt(k, 1).toString());
//        int curEcu = Integer.parseInt(tableModel.getValueAt(k, 2).toString());
//
//        if ((net == curNet && ecu == curEcu) || (net == curNet && ecu == 255)) {
//            isExist = true;
//            break;
//        }
//    }
//
//    if (!isExist) {
//        JOptionPane.showMessageDialog(this, "设备不存在，请先接入设备或刷新列表", "提示", JOptionPane.WARNING_MESSAGE);
//        return;
//    }
//
//    if (!CanTaskThread.IsWorking()) {
//        JOptionPane.showMessageDialog(this, "CAN设备未打开，请先打开CAN设备", "提示", JOptionPane.WARNING_MESSAGE);
//        return;
//    }
//
//    if (UserMsgRecord.IsAllInTrasmitModel(1, net, ecu) == -1) {
//        JOptionPane.showMessageDialog(this, "存在设备未进入转发模式", "提示", JOptionPane.WARNING_MESSAGE);
//        return;
//    }
//
////    if (CanLoadConfigFrame.Initflag != 0) {
////        JOptionPane.showMessageDialog(this, "未配置烧录设备类型", "提示", JOptionPane.WARNING_MESSAGE);
////        return;
////    }
//
//    if (UserExplainFile.IsHasFile() == -1) {
//        OpenCanLoaderFile();
//    }
//
//    int sectionNum = UserExplainFile.Flash_SectionNum;
//    if (UserExplainFile.IsHasFile() == -1 || sectionNum <= 0) {
//        JOptionPane.showMessageDialog(this, "烧录数据段为0，请确认加载的文件是否正确", "提示", JOptionPane.WARNING_MESSAGE);
//        return;
//    }
//
//    startButton.setEnabled(true); // 激活开始烧录按钮
//    UserCanMsgApi.Can_IntoUpdataCmd(net, ecu, sectionNum);
//}
//
//    
//  private void handleExitLoadClick() {
//    int net = UserLoadFlash.LoadNet;
//    int ecu = UserLoadFlash.LoadEcu;
//
//    if (!CanTaskThread.IsWorking()) {
//        JOptionPane.showMessageDialog(this, "CAN设备未打开，请先打开CAN设备", "提示", JOptionPane.WARNING_MESSAGE);
//        return;
//    }
//
//    UserLoadFlash.PCWorkState = 0;
//    UserCanMsgApi.Can_OutOfUpdataCmd(net, ecu);
//
//    startButton.setEnabled(false);        // 禁用“开始烧录”
//    forwardButton.setEnabled(true);       // 启用“进入转发”
//    exitForwardButton.setEnabled(true);   // 启用“退出转发”
//    resetButton.setEnabled(true);         // 启用“重置设备”
//}
//  
//
//    
//  private void handleStartLoadClick() {
//      
//    
//    int net = UserLoadFlash.LoadNet;
//    int ecu = UserLoadFlash.LoadEcu;
//
//    if (!CanTaskThread.IsWorking()) {
//        JOptionPane.showMessageDialog(this, "CAN设备未打开，请先打开CAN设备", "提示", JOptionPane.WARNING_MESSAGE);
//        return;
//    }
//
//    if (UserExplainFile.IsHasFile() == -1) {
//        OpenCanLoaderFile();
//    }
//
//    if (UserExplainFile.IsHasFile() == -1 || UserExplainFile.Flash_SectionNum <= 0) {
//        JOptionPane.showMessageDialog(this, "烧录数据段为0，请确认加载的文件是否正确", "提示", JOptionPane.WARNING_MESSAGE);
//        return;
//    }
//
//    if (UserMsgRecord.IsCanLoadReadyState(net, ecu) != 0) {
//        JOptionPane.showMessageDialog(this, "目标设备未准备好烧录", "提示", JOptionPane.WARNING_MESSAGE);
//        return;
//    }
//
//    if (UserLoadFlash.PCWorkState == 0)
//    {
//        UserLoadFlash.PCWorkState = 1;
//        new UserUpdataFlashTask(net, ecu, this).start(); // 传入 mainFrame 的引用
//    } else {
//        JOptionPane.showMessageDialog(this, "正在烧录中...", "提示", JOptionPane.WARNING_MESSAGE);
//        return;
//    }
//
//    startButton.setEnabled(false);
//    forwardButton.setEnabled(false);
//    resetButton.setEnabled(false);
//}
//
//
//     public void SetCanDeviceState(int state) {
//    SwingUtilities.invokeLater(() -> {
//        if (state > 0) {
//            text_CANSTATE.setText("连接");
//        } else {
//            text_CANSTATE.setText("未连接");
//        }
//    });
//}
//    
//    public void resetSystem() {
//    SwingUtilities.invokeLater(() -> {
//        resetDeviceTable();  // 保持原有私有方法不变
//        progressBar.setValue(0);
//        statusLabel.setText("系统已重置");
//    });
//    
//    
//}
//      public void clearTable() {
//        tableModel.setRowCount(0);
//    }
//      
//      public void enableResetButton() {
//    SwingUtilities.invokeLater(() -> {
//        resetButton.setEnabled(true);
//    });
//}
//     
//    private void handleOpenCanClick() {
//    if (CanTaskThread.IsWorking()) {
//        JOptionPane.showMessageDialog(this, "CAN 已经打开", "提示", JOptionPane.INFORMATION_MESSAGE);
//        UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff);
//        return;
//    }
//
//    System.out.println("准备启动线程");
//
//    if (canTaskThread == null) {
//        canTaskThread = new CanTaskThread(this);
//        canTaskThread.start();
//        System.out.println("线程已调用 start()");可考虑在构造函数中要求提供连接参数：
//    }
//
//    int result = CanTaskThread.StartCan(this); 可考虑在构造函数中要求提供连接参数：
//    if (-1 != result) 
//    {
//        SetCanDeviceState(1); // 更新 CAN 状态为“连接”
//        JOptionPane.showMessageDialog(this, "CAN 打开成功", "成功", JOptionPane.INFORMATION_MESSAGE);
//        UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff);
//    } 
//    else {
//        SetCanDeviceState(0); // 更新 CAN 状态为“未连接”
//        JOptionPane.showMessageDialog(this, "CAN 打开失败", "错误", JOptionPane.ERROR_MESSAGE);
//    }
//}
//        public boolean tryOpenCan() {
//        if (CanTaskThread.IsWorking()) {
//            System.out.println("CAN 已经打开");
//            UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff);
//            return true;
//        }
//
//        System.out.println("准备启动线程");
//
//        if (canTaskThread == null) {
//            canTaskThread = new CanTaskThread(this);
//            canTaskThread.start();
//            System.out.println("线程已调用 start()");
//        }
//
//        int result = CanTaskThread.StartCan(this); 
//        if (-1 != result) {
//            SetCanDeviceState(1); // 更新状态为“连接”
//            System.out.println("CAN 打开成功");
//            UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff);
//            return true;
//        } else {
//            SetCanDeviceState(0); // 更新状态为“未连接”
//            System.err.println("CAN 打开失败");
//            return false;
//        }
//    }
//
//
//      
//    public void updateDeviceTable(int net, int ecu, int bootVersion, int programVersion, int runModel,
//                              int runState, int ecutype, int cannum) {
//        if (net == 255) {
//        return;
//    }
//    SwingUtilities.invokeLater(() -> {
//        String[] device = new String[9];
//        device[0] = Integer.toString(deviceTable.getRowCount() + 1); // 序号
//        device[1] = Integer.toString(net);  // 网络号
//        device[2] = Integer.toString(ecu);  // ECU号
//
//        device[3] = "v" + ((bootVersion >> 8) & 0xff) + "." + (bootVersion & 0xff); // Boot版本
//        device[4] = "v" + ((programVersion >> 8) & 0xff) + "." + (programVersion & 0xff); // 程序版本
//
//        // 运行模式
//        if (runModel == 0) 
//        {
//            device[5] = "转发模式";
//        } else if (runModel == 1) {
//            device[5] = "烧录模式";
//        } else if (runModel == 2) {
//            device[5] = "应用程序运行模式";
//        } else {
//            device[5] = "未知模式";
//        }
//
//        // 运行状态
//        switch (runState) {
//            case 0:
//                device[6] = "无应用程序转发状态";
//                break;
//            case 1:
//                device[6] = "应用程序转发状态";
//                break;
//            case 2:
//                device[6] = "烧录准备";
//                break;
//            case 3:
//                device[6] = "烧录准备失败";
//                break;
//            case 4:
//                device[6] = "烧录就绪";
//                break;
//            case 5:
//                device[6] = "正在传输";
//                break;
//            case 6:
//                device[6] = "传输失败";
//                break;
//            case 7:
//                device[6] = "传输成功";
//                break;
//            case 8:
//                device[6] = "烧录失败";
//                break;
//            case 9:
//                device[6] = "烧录成功";
//                break;
//            case 10:
//                device[6] = "烧录成功";
//                break;
//            default:
//                device[6] = "应用程序运行状态";
//                break;
//        }
//
//        // ECU类型
//        if (ecutype == 0) {
//            device[7] = "MC9S08DZ60";
//        } else if (ecutype == 1) {
//            device[7] = "MC9S12XEQ512";
//        } else if (ecutype == 2) {
//            device[7] = "TM4C129ENDPT";
//        } else {
//            device[7] = "未知类型";
//        }
//
//        // CAN口号
//        if (cannum == 0xFF) {
//            device[8] = "未知CAN口";
//        } else {
//            device[8] = "CAN" + cannum;
//        }
//
//        // 是否已存在
//        for (int i = 0; i < deviceTable.getRowCount(); i++) {
//            int existingNet = Integer.parseInt(tableModel.getValueAt(i, 1).toString());
//            int existingEcu = Integer.parseInt(tableModel.getValueAt(i, 2).toString());
//
//            if (existingNet == net && existingEcu == ecu) {
//                // 替换已有项
//                for (int j = 0; j < 9; j++) {
//                    tableModel.setValueAt(device[j], i, j);
//                }
//                return;
//            }
//        }
//
//        // 新增项
//        tableModel.addRow(device);
//    });
//}
//    
//    public CanTaskThread getCanTaskThread() {
//    return canTaskThread;
//}
//
//    public void RemoveAllDevice() {
//    // 清空设备记录
//    UserMsgRecord.RemoveAll();
//
//    // 清空表格内容（假设你有个 tableModel）
//    tableModel.setRowCount(0); // JTable 使用 DefaultTableModel 时这么清空
//     UserCanMsgApi.Can_SearchDeviceCmd(0xff, 0xff);
//}
//
//}