package com.mycompany.UDPClient;

import com.mycompany.canloader.ConsoleCanLoader;
import com.mycompany.canloader.Log;
import static com.mycompany.canloader.UserConfig.e_CANLOAD_MODEL;
import com.mycompany.canloader.UserExplainFile;
import static com.mycompany.canloader.UserConfig.e_INTOLOAD_CMD;
import static com.mycompany.canloader.UserConfig.e_INTTRANSMIT_CMD;
import static com.mycompany.canloader.UserConfig.e_OUTLOAD_CMD;
import static com.mycompany.canloader.UserConfig.e_OUTTRANSMIT_CMD;
import static com.mycompany.canloader.UserConfig.e_PROGRAME_MODEL;
import static com.mycompany.canloader.UserConfig.e_TRANSMIT_MODEL;
import com.mycompany.canloader.UserLoadFlash;
import com.mycompany.canloader.UserMsgRecord;

/**
 *
 • @author sunwoda

 */
public class TcpLoader  implements Runnable 
{
    private final ConsoleCanLoader consoleLoader; // 控制台加载器实例，用于与控制台交互
    private final String serverIP;
    private final int serverPort;
    private int step = 0; // 当前步骤索引，-1 表示初始状态
    /**
     ◦ 构造函数，初始化一键升级任务。

     ◦ @param consoleLoader 控制台加载器实例，用于访问设备列表和状态

     */
    public TcpLoader(ConsoleCanLoader consoleLoader,String ip, int Port) {
        this.consoleLoader = consoleLoader; // 保存控制台加载器引用
        this.serverIP = ip;
        this.serverPort = Port;
    }
    
    @Override  // 添加 @Override 注解确保正确重写
    public void run()
    {
        try
        {
            // 初始化一个实例
            UDPClient client  = new UDPClient(consoleLoader);
            
            while(step != -1)
            {
                switch(step)
                {
                    case 0: // 建立TCP连接           
                        if(client.Connect(serverIP, serverPort) != 0)
                        {
                            showMessage("tcp connect step TCP连接失败");
                            step = -1;
                            return;
                        }
                        
                        // 启动一个线程
                        client.start();
                        Thread.sleep(2000);
                        
                        // 等待连接真正就绪（例如：轮询或超时机制）
                        if (!waitUntilReady(client, 5000)) { // 自定义等待函数
                            showMessage("tcp connect step timeout waiting for ready");
                            step = -1;
                            return;
                        }      
                        
                        step = 1;   // 进入下一步
                        break;

                    case 1: // 检查设备状态并进入转发
                        if (client.IsReady() != 0) 
                        {
                            showMessage("in transmit step message_disconnect");
                            step = -1;
                            return;
                        }
                        
                        // 检测是否已经在烧录模式，若在烧录模式则退出
                        if(client.runmodel == e_CANLOAD_MODEL)
                        {
                            client.flashCmd.SendCmdMessage(e_OUTLOAD_CMD);
                            Log.getInstance().info("out load cmd! ");
                        }
                        else
                        {
                            // 检查设备列表是否为空
                            if (!consoleLoader.deviceTableData.isEmpty()) 
                            {
                                client.flashCmd.ProSoftCmdMsg(e_INTTRANSMIT_CMD);
                                step = 2;
                                Thread.sleep(5000);
                                Log.getInstance().info("in transmit cmd! ");
                            }
                            else 
                            {
                                showMessage("Device list is empty.");
                                step = -1; // 设备列表为空，退出
                            }
                        }
                        break;

                    case 2:
                        client.Close();
                        if (client != null) 
                        {
                            client.Close();
                            client = null;
                        }
                        Thread.sleep(5000);// 延时5s
                        
                        client = new UDPClient(consoleLoader);
                        boolean connected = false;
                        for (int i = 0; i < 3; i++) {
                            if (client.Connect(serverIP, serverPort) == 0) {
                                
                                client.start();
                                connected = true;
                                break;
                            }
                            else
                            {
                                Log.getInstance().info("retey connect server ip! ");
                            }
                            Thread.sleep(5000);
                        }
                        if (!connected) {
                            showMessage("connect step message_connectfail");
                            step = -1;
                            return;
                        }
                        // 等待连接真正就绪（例如：轮询或超时机制）
                        if (!waitUntilReady(client, 5000)) { // 自定义等待函数
                            showMessage("connect step timeout waiting for ready");
                            step = -1;
                            return;
                        }
                        step = 3; // 确认就绪后再进入下一步
                        break;

                    case 3: //进入烧录指令
                        if(client.IsReady() != 0)
                        {
                            showMessage("load step message_disconnect");
                            step = -1;
                            return;
                        }
                        client.flashCmd.SendCmdMessage(e_INTOLOAD_CMD);
                        step = 4;
                        Thread.sleep(2000);
                        break;

                    case 4: //检查hex文件解析

                        if (client.IsUpdate() == true) 
                        {
                            showMessage("file step message_burning");
                            step = -1;
                            return;
                        }

                        // 加载烧录标志
                        if (client.IsReady() == 0) 
                        {
                            client.flashUpdataStart();
                            step = 5;
                        } 
                        else 
                        {
                            showMessage("file step message_disconnect");
                            step = -1;
                            return;
                        }
                        break;

                    case 5: // 检查是否烧录结束，结束则退出烧录
                        if(client.IsUpdate() == false)
                        {
                            if(client.IsReady() == 0)
                            {
                                if(client.runmodel == e_CANLOAD_MODEL)
                                {
                                    client.flashCmd.SendCmdMessage(e_OUTLOAD_CMD);
                                }
                                else
                                {
                                    step = 6;
                                }
                                Thread.sleep(2000);
                            }
                            else
                            {
                                showMessage("load end step message_disconnect");
                                step = -1;
                                return;
                            }
                        }
                        break;
                    
                    case 6: // 退出转发
                        if(client.IsReady() == 0)
                        {
//                            if(client.runmodel == e_TRANSMIT_MODEL)
//                            {
                            for(int i = 0;i < 3;i++)
                            {
                                client.flashCmd.SendCmdMessage(e_OUTTRANSMIT_CMD);
                                Thread.sleep(2000);
                            }
                            step = 7;
                                
//                            }
                            
                        }
                        else
                        {
                            showMessage("out transmit step message_disconnect");
                            step = -1;
                            return;
                        }
                        
                        break;
                        
                    case 7: // 关闭socket,退出升级
                        client.flashUpdataStop();
                        Log.getInstance().info("tcp upgrade task completed. Program will now exit.");
                        System.exit(0); // 烧录完成，退出程序
                        step = -1; // 标记完成
                        break;
                }
            }
        }
        catch (Exception ex)
        {
            ex.printStackTrace(); // 打印异常堆栈
            Log.getInstance().error_e("tcp loader upgrade failed", ex); // 记录异常日志
        }
    }
    
     /**
     ◦ 在控制台显示消息并记录警告日志。

     ◦ @param msg 要显示的消息内容

     */
    private void showMessage(String msg) 
    {
        Log.getInstance().warn("tcp upgrade: " + msg); // 记录警告日志
    }
    
    private boolean waitUntilReady(UDPClient client, long timeoutMs) throws InterruptedException {
        long start = System.currentTimeMillis();
        while (client.IsReady() != 0) {
            if (System.currentTimeMillis() - start > timeoutMs) {
                return false;
            }
            Thread.sleep(100);
        }
        return true;
    }
}